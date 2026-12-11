from __future__ import annotations
from collections import OrderedDict
import hashlib
import threading
import time


class _Shard:
    def __init__(self):
        self.lock = threading.Lock()
        self.entries = OrderedDict()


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
        self.audit_hooks = []
        self._audit_lock = threading.Lock()

        self._pool_sem = threading.BoundedSemaphore(pool_size)
        self._pool_lock = threading.Lock()
        self._pool_free = list(range(pool_size))

        self.cfg_version = 1
        self.cfg_weights = {"primary": 1.0, "canary": 0.0}
        self.cfg_rate_limit = 1000

    def shard_of(self, key: str) -> int:
        h = hashlib.md5(key.encode("utf-8")).digest()
        return int.from_bytes(h[:4], "little") % self.num_shards

    def put(self, key: str, value: str, ttl: float = 60.0, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        exp = ts + ttl
        sh = self.shards[self.shard_of(key)]
        with sh.lock:
            sh.entries[key] = (value, exp)
            sh.entries.move_to_end(key)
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
        s_lock = self.shards[src].lock
        d_lock = self.shards[dst].lock
        if not s_lock.acquire(timeout=0.15):
            raise RuntimeError("LOCK_TIMEOUT")
        try:
            item = self.shards[src].entries.get(key)
            time.sleep(0.0002)
            if not d_lock.acquire(timeout=0.15):
                raise RuntimeError("LOCK_TIMEOUT")
            try:
                if item is None:
                    return False
                del self.shards[src].entries[key]
                self.shards[dst].entries[key] = item
                return True
            finally:
                d_lock.release()
        finally:
            s_lock.release()

    def pool_available(self) -> int:
        with self._pool_lock:
            return len(self._pool_free)

    def execute_with_conn(self, payload: dict, handler) -> dict:
        if not self._pool_sem.acquire(timeout=0.1):
            raise TimeoutError("connection pool exhausted")
        with self._pool_lock:
            conn_id = self._pool_free.pop()
        result = handler(conn_id, payload)
        with self._pool_lock:
            self._pool_free.append(conn_id)
        self._pool_sem.release()
        return result

    def get_or_load(self, key: str, loader, ttl: float = 60.0) -> str:
        sh = self.shards[self.shard_of(key)]
        with sh.lock:
            now = time.monotonic()
            item = sh.entries.get(key)
            if item is not None and item[1] > now:
                return item[0]
            val = loader(key)
            sh.entries[key] = (val, time.monotonic() + ttl)
            return val

    def reload_config(self, version: int, weights: dict[str, float], rate_limit: int) -> None:
        if not isinstance(version, int) or version < 1 or not isinstance(rate_limit, int) or rate_limit < 1:
            raise ValueError("invalid version or rate_limit")
        if not weights or any(v < 0.0 for v in weights.values()) or abs(sum(weights.values()) - 1.0) > 1e-9:
            raise ValueError("invalid weights")
        self.cfg_version = version
        time.sleep(0.0001)
        self.cfg_weights.clear()
        for k, v in weights.items():
            self.cfg_weights[k] = float(v)
        time.sleep(0.0001)
        self.cfg_rate_limit = rate_limit

    def read_config_snapshot(self) -> tuple[int, dict[str, float], int]:
        return self.cfg_version, dict(self.cfg_weights), self.cfg_rate_limit
