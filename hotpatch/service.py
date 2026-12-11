from __future__ import annotations

from collections import OrderedDict, deque
import hashlib
import threading
import time
from typing import Any


class _Shard:
    """One shard's cache state.

    ``lock`` guards ``entries`` and the single-flight registry entries that
    belong to this shard.  Critical sections only touch in-memory data and
    never perform blocking I/O or wait on another lock.
    """

    __slots__ = ("lock", "entries")

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.entries: "OrderedDict[str, tuple[str, float]]" = OrderedDict()


class _Flight:
    """A single in-progress loader invocation shared by concurrent waiters."""

    __slots__ = ("event", "result", "error")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None


class ServiceRuntime:
    def __init__(
        self,
        num_shards: int = 4,
        max_entries_per_shard: int = 256,
        pool_size: int = 8,
        max_audit_records: int = 512,
    ):
        if num_shards < 1 or max_entries_per_shard < 1 or pool_size < 1 or max_audit_records < 1:
            raise ValueError("invalid runtime parameters")
        self.num_shards = num_shards
        self.max_entries_per_shard = max_entries_per_shard
        self.pool_size = pool_size
        self.max_audit_records = max_audit_records

        self.shards = [_Shard() for _ in range(num_shards)]

        # Bounded audit / listener state.  A deque with a fixed maximum length
        # drops the oldest records automatically, so audit records and the
        # callback closures they capture can never grow with write volume.
        self.audit_hooks: deque = deque(maxlen=max_audit_records)
        self._audit_lock = threading.Lock()

        # Connection pool.  The semaphore permit count stays exactly in sync
        # with ``_pool_free``: a leased slot is returned to the free list
        # BEFORE the matching semaphore permit is released.
        self._pool_sem = threading.BoundedSemaphore(pool_size)
        self._pool_lock = threading.Lock()
        self._pool_free: list[int] = list(range(pool_size))

        # Per-key single-flight flights.  Lookup/registration is guarded by the
        # owning shard's lock; the leader's loader always runs without it.
        self._inflight: dict[str, _Flight] = {}

        # Atomic config: one snapshot triple published by a single reference
        # swap.  reload validates and builds a brand-new triple; the published
        # weights mapping is never mutated afterwards.
        self._config: tuple[int, dict[str, float], int] = (
            1,
            {"primary": 1.0, "canary": 0.0},
            1000,
        )

    # -- backward-compatible read-only views of the published config --------
    @property
    def cfg_version(self) -> int:
        return self._config[0]

    @property
    def cfg_weights(self) -> dict[str, float]:
        return self._config[1]

    @property
    def cfg_rate_limit(self) -> int:
        return self._config[2]

    def shard_of(self, key: str) -> int:
        h = hashlib.md5(key.encode("utf-8")).digest()
        return int.from_bytes(h[:4], "little") % self.num_shards

    # -- cache maintenance --------------------------------------------------
    @staticmethod
    def _purge_expired_locked(shard: _Shard, now: float) -> None:
        entries = shard.entries
        expired = [key for key, (_value, exp) in entries.items() if exp <= now]
        for key in expired:
            del entries[key]

    def _enforce_capacity_locked(self, shard: _Shard) -> None:
        entries = shard.entries
        while len(entries) > self.max_entries_per_shard:
            # The front of the OrderedDict is the least-recently-accessed key.
            entries.popitem(last=False)

    def put(self, key: str, value: str, ttl: float = 60.0, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        exp = ts + ttl
        shard = self.shards[self.shard_of(key)]
        with shard.lock:
            shard.entries[key] = (value, exp)
            shard.entries.move_to_end(key)
            # Actively reclaim expired entries, then enforce the per-shard LRU
            # capacity bound on every write.
            self._purge_expired_locked(shard, ts)
            self._enforce_capacity_locked(shard)
        with self._audit_lock:
            self.audit_hooks.append((key, exp, lambda k=key: k))

    def get(self, key: str, now: float | None = None) -> str | None:
        ts = time.monotonic() if now is None else now
        sh = self.shards[self.shard_of(key)]
        with sh.lock:
            item = sh.entries.get(key)
            if item is None:
                return None
            val, exp = item
            if exp <= ts:
                del sh.entries[key]
                return None
            sh.entries.move_to_end(key)
            return val

    def entry_count(self) -> int:
        total = 0
        for sh in self.shards:
            with sh.lock:
                total += len(sh.entries)
        return total

    def audit_count(self) -> int:
        with self._audit_lock:
            return len(self.audit_hooks)

    def transfer_shard(self, src: int, dst: int, key: str) -> bool:
        if src < 0 or src >= self.num_shards or dst < 0 or dst >= self.num_shards:
            raise ValueError("shard out of range")

        if src == dst:
            # The per-shard lock is a non-reentrant threading.Lock, so take it
            # exactly once and answer from the protected dictionary.
            shard = self.shards[src]
            with shard.lock:
                return key in shard.entries

        # Strict global lock ordering by shard index: a cross-shard transfer
        # always acquires the lower-index lock first and the higher-index lock
        # second.  Concurrent bidirectional migrations (src->dst and dst->src)
        # cannot form a hold-and-wait cycle and are deadlock-free by
        # construction.  No sleep, loader call or other blocking operation
        # happens while either lock is held.
        if src < dst:
            lock_first = self.shards[src].lock
            lock_second = self.shards[dst].lock
        else:
            lock_first = self.shards[dst].lock
            lock_second = self.shards[src].lock

        with lock_first:
            with lock_second:
                src_shard = self.shards[src]
                dst_shard = self.shards[dst]
                item = src_shard.entries.get(key)
                if item is None:
                    return False
                # The move completes inside one critical section covering both
                # shards: publish at the destination and remove from the
                # source.  The migrated key is neither duplicated nor lost, so
                # the cross-shard total stays conserved.
                dst_shard.entries[key] = item
                dst_shard.entries.move_to_end(key)
                del src_shard.entries[key]
                return True

    def pool_available(self) -> int:
        with self._pool_lock:
            return len(self._pool_free)

    def execute_with_conn(self, payload: dict, handler) -> dict:
        if not self._pool_sem.acquire(timeout=0.1):
            raise TimeoutError("connection pool exhausted")

        conn_id: int | None = None
        try:
            with self._pool_lock:
                conn_id = self._pool_free.pop()
            try:
                return handler(conn_id, payload)
            finally:
                # Unconditional lease return on every outcome -- normal return,
                # ValueError/RuntimeError from the handler, or any BaseException.
                # The slot is restored before the permit is released so the
                # free list and semaphore accounting never diverge.
                with self._pool_lock:
                    self._pool_free.append(conn_id)
        finally:
            self._pool_sem.release()

    def get_or_load(self, key: str, loader, ttl: float = 60.0) -> str:
        shard = self.shards[self.shard_of(key)]
        now = time.monotonic()

        with shard.lock:
            item = shard.entries.get(key)
            if item is not None and item[1] > now:
                shard.entries.move_to_end(key)
                return item[0]

            # Cache lookup and flight registration are atomic under the shard
            # lock, closing the race where a late caller could observe both a
            # cache miss and no in-flight load and start a duplicate source call.
            flight = self._inflight.get(key)
            if flight is None:
                flight = _Flight()
                self._inflight[key] = flight
                leader = True
            else:
                leader = False

        if not leader:
            # Share the leader's in-progress result.  The leader always signals
            # the event on success and failure, so waiters receive the shared
            # value or the propagated exception -- never dead-wait.
            flight.event.wait()
            if flight.error is not None:
                raise flight.error
            return flight.result

        # Leader: run the expensive source load OUTSIDE the shard lock so reads
        # on the same shard (and all other shards) stay fully concurrent.
        try:
            value = loader(key)
        except BaseException as exc:
            with shard.lock:
                self._inflight.pop(key, None)
                flight.error = exc
            flight.event.set()
            raise

        loaded_at = time.monotonic()
        with shard.lock:
            shard.entries[key] = (value, loaded_at + ttl)
            shard.entries.move_to_end(key)
            self._purge_expired_locked(shard, loaded_at)
            self._enforce_capacity_locked(shard)
            self._inflight.pop(key, None)
            flight.result = value
        flight.event.set()
        return value

    def reload_config(
        self,
        version: int,
        weights: dict[str, float],
        rate_limit: int,
    ) -> None:
        # Validate and build the replacement snapshot before any publication;
        # an invalid config raises ValueError and leaves the live config intact.
        if not isinstance(version, int) or version < 1:
            raise ValueError("invalid version")
        if not isinstance(rate_limit, int) or rate_limit < 1:
            raise ValueError("invalid rate_limit")
        if not weights or any(v < 0.0 for v in weights.values()):
            raise ValueError("invalid weights")
        if abs(sum(weights.values()) - 1.0) > 1e-9:
            raise ValueError("invalid weights")

        snapshot: tuple[int, dict[str, float], int] = (
            version,
            {k: float(v) for k, v in weights.items()},
            rate_limit,
        )
        # One atomic reference swap publishes the complete coherent snapshot;
        # the weights dict is freshly built and never mutated afterwards.
        self._config = snapshot

    def read_config_snapshot(self) -> tuple[int, dict[str, float], int]:
        version, weights, rate_limit = self._config
        # Copy the published weights so callers cannot mutate live state; the
        # copy is taken from one immutable snapshot triple.
        return version, dict(weights), rate_limit
