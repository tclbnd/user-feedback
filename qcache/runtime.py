from __future__ import annotations

import hashlib
import heapq
import json
import resource
import sys
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class CacheEntry:
    key: str
    value: str
    ver: int
    neg: bool
    tags: tuple[str, ...]
    expire_ms: int
    size_bytes: int


def _entry_bytes(key: str, value: str, tags: tuple[str, ...]) -> int:
    # Exact billing: key bytes + value bytes + sorted-unique tag bytes.
    return (
        len(key.encode("utf-8"))
        + len(value.encode("utf-8"))
        + sum(len(t.encode("utf-8")) for t in tags)
    )


class QueryCache:
    def __init__(self, max_bytes: int, ttl_ms: int, neg_ttl_ms: int) -> None:
        self.max_bytes = max_bytes
        self.ttl_ms = ttl_ms
        self.neg_ttl_ms = neg_ttl_ms
        self.mono_ms = 0
        self.wall_ms = 0
        self.used_bytes = 0
        self.entries: OrderedDict[str, CacheEntry] = OrderedDict()
        self.tag_index: dict[str, set[str]] = {}
        self.fence: dict[str, int] = {}

        self.hits = 0
        self.neg_hits = 0
        self.misses = 0
        self.evictions = 0
        self.stale_rejected = 0
        self.tag_invalidations = 0

        # Lazy expiry heap of (expire_ms, seq, key); stale entries are
        # skipped by cross-checking the live entry's expire_ms.
        self._exp_heap: list[tuple[int, int, str]] = []
        self._exp_seq = 0

    def _remove_key(self, key: str) -> None:
        ent = self.entries.pop(key, None)
        if ent is None:
            return
        self.used_bytes -= ent.size_bytes
        for t in ent.tags:
            s = self.tag_index.get(t)
            if s is not None:
                s.discard(key)
                if not s:
                    del self.tag_index[t]

    def _purge_expired_key(self, key: str) -> bool:
        ent = self.entries.get(key)
        if ent is not None and self.mono_ms >= ent.expire_ms:
            self._remove_key(key)
            return True
        return False

    def _purge_all_expired(self) -> None:
        # Amortized O(expired) sweep via the expiry heap.
        h = self._exp_heap
        mono = self.mono_ms
        entries = self.entries
        while h and h[0][0] <= mono:
            exp, _seq, key = heapq.heappop(h)
            ent = entries.get(key)
            if ent is not None and ent.expire_ms == exp:
                self._remove_key(key)

    def advance(self, delta_ms: int) -> None:
        self.mono_ms += delta_ms
        self.wall_ms += delta_ms

    def clock_set(self, wall_ms: int) -> None:
        # Wall-clock jumps (including backward ones) only update the wall
        # snapshot; the monotonic clock and all expiry decisions are immune.
        self.wall_ms = wall_ms

    def _put_internal(self, key: str, value: str, ver: int, neg: bool, tags_raw: list[str]) -> None:
        # Version fence: reject stale writes without touching any state.
        prev_fence = self.fence.get(key)
        if prev_fence is not None and ver < prev_fence:
            self.stale_rejected += 1
            return
        self.fence[key] = ver

        tags = tuple(sorted(set(tags_raw)))
        val = "" if neg else value
        sz = _entry_bytes(key, val, tags)

        # Remove previous version of this key first.
        self._remove_key(key)

        # A single entry larger than the quota is never stored and must
        # never cause the eviction of other healthy entries.
        if sz > self.max_bytes:
            return

        # Reclaim space: purge expired entries first (not counted as
        # evictions), then evict live entries in strict LRU order.
        if self.used_bytes + sz > self.max_bytes:
            self._purge_all_expired()
            while self.used_bytes + sz > self.max_bytes and self.entries:
                oldest_k = next(iter(self.entries))
                self._remove_key(oldest_k)
                self.evictions += 1

        ttl = self.neg_ttl_ms if neg else self.ttl_ms
        ent = CacheEntry(
            key=key,
            value=val,
            ver=ver,
            neg=neg,
            tags=tags,
            expire_ms=self.mono_ms + ttl,
            size_bytes=sz,
        )
        self.entries[key] = ent
        self.used_bytes += sz
        for t in tags:
            self.tag_index.setdefault(t, set()).add(key)
        heapq.heappush(self._exp_heap, (ent.expire_ms, self._exp_seq, key))
        self._exp_seq += 1

    def put(self, key: str, value: str, ver: int, tags: list[str]) -> None:
        self._put_internal(key, value, ver, False, tags)

    def put_neg(self, key: str, ver: int, tags: list[str]) -> None:
        self._put_internal(key, "", ver, True, tags)

    def delete(self, key: str, ver: int) -> None:
        # Logical delete always applies; the fence only moves forward.
        prev_fence = self.fence.get(key)
        self.fence[key] = ver if prev_fence is None else max(prev_fence, ver)
        self._remove_key(key)

    def invalidate_tag(self, tag: str) -> None:
        self.tag_invalidations += 1
        keys = self.tag_index.get(tag)
        if not keys:
            return
        # Cascade: remove every entry carrying this tag; _remove_key also
        # scrubs the key from all other tag inverted indexes.
        for k in sorted(keys):
            self._remove_key(k)

    def get(self, key: str) -> dict[str, Any]:
        self._purge_expired_key(key)
        ent = self.entries.get(key)
        if ent is None:
            self.misses += 1
            return {"op": "get", "key": key, "status": "miss", "value": "", "ver": 0}
        # A valid hit (positive or negative) refreshes LRU recency.
        self.entries.move_to_end(key)
        if ent.neg:
            self.neg_hits += 1
            return {"op": "get", "key": key, "status": "neg_hit", "value": "", "ver": ent.ver}
        self.hits += 1
        return {"op": "get", "key": key, "status": "hit", "value": ent.value, "ver": ent.ver}

    def stats(self) -> dict[str, Any]:
        self._purge_all_expired()
        return {
            "op": "stats",
            "entries": len(self.entries),
            "used_bytes": self.used_bytes,
            "hits": self.hits,
            "neg_hits": self.neg_hits,
            "misses": self.misses,
            "evictions": self.evictions,
            "stale_rejected": self.stale_rejected,
            "tag_invalidations": self.tag_invalidations,
            "mono_ms": self.mono_ms,
        }


def _parse_int(tok: str, min_val: int) -> int | None:
    if not tok.isdigit():
        return None
    v = int(tok)
    return v if v >= min_val else None


def _parse_signed_int(tok: str) -> int | None:
    if not tok:
        return None
    s = tok[1:] if tok[0] == "-" else tok
    if not s.isdigit():
        return None
    return int(tok)


def _invalid() -> int:
    sys.stdout.write('{"ok":false,"error":"INVALID"}\n')
    return 1


def run_script(path: str) -> list[dict[str, Any]] | None:
    try:
        raw_lines = Path(path).read_text(encoding="utf-8").splitlines()
    except Exception:
        return None

    cmds: list[list[str]] = []
    for ln in raw_lines:
        toks = ln.strip().split()
        if not toks or toks[0].startswith("#"):
            continue
        cmds.append(toks)
    if not cmds or cmds[0][0] != "INIT" or len(cmds[0]) != 4:
        return None

    mb = _parse_int(cmds[0][1], 1)
    ttl = _parse_int(cmds[0][2], 1)
    nttl = _parse_int(cmds[0][3], 1)
    if mb is None or ttl is None or nttl is None:
        return None

    qc = QueryCache(mb, ttl, nttl)
    outs: list[dict[str, Any]] = []

    for toks in cmds[1:]:
        op = toks[0]
        if op == "INIT":
            return None
        if op == "PUT":
            if len(toks) < 4:
                return None
            ver = _parse_int(toks[3], 0)
            if ver is None:
                return None
            qc.put(toks[1], toks[2], ver, toks[4:])
        elif op == "PUT_NEG":
            if len(toks) < 3:
                return None
            ver = _parse_int(toks[2], 0)
            if ver is None:
                return None
            qc.put_neg(toks[1], ver, toks[3:])
        elif op == "GET":
            if len(toks) != 2:
                return None
            outs.append(qc.get(toks[1]))
        elif op == "DEL":
            if len(toks) != 3:
                return None
            ver = _parse_int(toks[2], 0)
            if ver is None:
                return None
            qc.delete(toks[1], ver)
        elif op == "INVALIDATE_TAG":
            if len(toks) != 2:
                return None
            qc.invalidate_tag(toks[1])
        elif op == "ADVANCE":
            if len(toks) != 2:
                return None
            d = _parse_int(toks[1], 0)
            if d is None:
                return None
            qc.advance(d)
        elif op == "CLOCK_SET":
            if len(toks) != 2:
                return None
            w = _parse_signed_int(toks[1])
            if w is None:
                return None
            qc.clock_set(w)
        elif op == "STATS":
            if len(toks) != 1:
                return None
            outs.append(qc.stats())
        else:
            return None

    return outs


def _peak_rss_bytes() -> int:
    ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(ru) if sys.platform == "darwin" else int(ru) * 1024


def run_bench() -> tuple[int, dict[str, Any]]:
    t0 = time.perf_counter()
    ops = 80000
    max_bytes = 8192
    qc = QueryCache(max_bytes=max_bytes, ttl_ms=500, neg_ttl_ms=100)

    rng = 0x123456789ABCDEF0
    ver_counter = 0
    inv_ok = True
    keys = [f"k{i:03d}" for i in range(400)]
    tags_pool = [f"t{i:02d}" for i in range(24)]

    for i in range(ops):
        rng = (rng * 6364136223846793005 + 1442695040888963407) & 0xFFFFFFFFFFFFFFFF
        sel = (rng >> 8) % 100
        k = keys[(rng >> 16) % 400]
        if sel < 45:
            ver_counter += 1
            t1 = tags_pool[(rng >> 28) % 24]
            t2 = tags_pool[(rng >> 36) % 24]
            # 15% of writes deliberately inject stale version!
            v_use = max(0, ver_counter - 50) if (sel < 7) else ver_counter
            qc.put(k, f"val_{ver_counter}", v_use, [t1, t2])
        elif sel < 58:
            ver_counter += 1
            t1 = tags_pool[(rng >> 28) % 24]
            qc.put_neg(k, ver_counter, [t1])
        elif sel < 86:
            qc.get(k)
        elif sel < 92:
            qc.invalidate_tag(tags_pool[(rng >> 28) % 24])
        elif sel < 97:
            qc.advance(15)
        else:
            # Backward wall-clock jump!
            qc.clock_set(qc.wall_ms - 100000)

        if (i & 1023) == 1023:
            if qc.used_bytes > max_bytes or qc.used_bytes < 0:
                inv_ok = False

    # Final invariant checks:
    # 1) Exact byte accounting & quota
    recalc = sum(_entry_bytes(e.key, e.value, e.tags) for e in qc.entries.values())
    if recalc != qc.used_bytes or qc.used_bytes > max_bytes:
        inv_ok = False
    # 2) Tag index consistency: every indexed key exists and owns that tag
    for tag, kset in qc.tag_index.items():
        for k in kset:
            e = qc.entries.get(k)
            if e is None or tag not in e.tags:
                inv_ok = False
    # 3) Explicit targeted invariant probe on a fresh instance (negative TTL, tag purge, stale fence, clock rollback)
    probe = QueryCache(max_bytes=120, ttl_ms=1000, neg_ttl_ms=150)
    probe.put("p1", "hello", 10, ["cat1", "cat2"])
    probe.put_neg("p2", 10, ["cat2"])
    probe.clock_set(-50000)
    probe.advance(200)
    if probe.get("p2")["status"] != "miss" or probe.get("p1")["status"] != "hit":
        inv_ok = False
    probe.invalidate_tag("cat1")
    if probe.get("p1")["status"] != "miss":
        inv_ok = False
    probe.put("p1", "old_refill", 5, ["cat1"])
    if probe.get("p1")["status"] != "miss" or probe.stale_rejected != 1:
        inv_ok = False

    st = qc.stats()
    dt = time.perf_counter() - t0
    chk_str = json.dumps(st, sort_keys=True, separators=(",", ":"))
    chk = hashlib.sha256(chk_str.encode("utf-8")).hexdigest()[:16]
    ok = inv_ok and st["stale_rejected"] > 0 and dt <= 0.45
    out = {
        "op": "bench",
        "ok": ok,
        "ops": ops,
        "used_bytes": st["used_bytes"],
        "invariants_ok": inv_ok,
        "checksum": chk,
        "seconds": round(dt, 6),
        "peak_rss_bytes": _peak_rss_bytes(),
    }
    return (0 if ok else 1), out


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) == 1 and args[0] == "bench":
        rc, out = run_bench()
        sys.stdout.write(json.dumps(out) + "\n")
        return rc
    if len(args) == 2 and args[0] == "run":
        outs = run_script(args[1])
        if outs is None:
            return _invalid()
        for o in outs:
            sys.stdout.write(json.dumps(o) + "\n")
        return 0
    return _invalid()
