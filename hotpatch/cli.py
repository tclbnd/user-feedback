from __future__ import annotations
import json
import resource
import sys
import threading
import time

from .service import ServiceRuntime

MASK64 = 0xFFFFFFFFFFFFFFFF


def _fnv1a64_hex(data: bytes) -> str:
    h = 14695981039346656037
    for b in data:
        h ^= b
        h = (h * 1099511628211) & MASK64
    return f"{h:016x}"


def _peak_rss_bytes() -> int:
    ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(ru) if sys.platform == "darwin" else int(ru) * 1024


def audit_deadlock() -> tuple[bool, dict]:
    rt = ServiceRuntime(num_shards=4, max_entries_per_shard=256)
    for i in range(40):
        rt.shards[0].entries[f"a{i}"] = (f"v{i}", time.monotonic() + 60.0)
        rt.shards[1].entries[f"b{i}"] = (f"v{i}", time.monotonic() + 60.0)
    errors = []
    barrier = threading.Barrier(2)

    def worker(src, dst, prefix):
        try:
            barrier.wait(timeout=1.0)
            for i in range(40):
                rt.transfer_shard(src, dst, f"{prefix}{i}")
            # Also verify same-shard transfer does not self-deadlock
            rt.transfer_shard(src, src, f"{prefix}0")
        except Exception as exc:
            errors.append(str(exc))

    t1 = threading.Thread(target=worker, args=(0, 1, "a"))
    t2 = threading.Thread(target=worker, args=(1, 0, "b"))
    t1.start()
    t2.start()
    t1.join(timeout=2.0)
    t2.join(timeout=2.0)
    alive = t1.is_alive() or t2.is_alive()
    total = rt.entry_count()
    ok = (not alive) and (len(errors) == 0) and (total == 80)
    return ok, {"errors": len(errors), "total_entries": total, "hung": alive}


def audit_memory() -> tuple[bool, dict]:
    rt = ServiceRuntime(num_shards=4, max_entries_per_shard=64, max_audit_records=128)
    base_t = 1000.0
    for i in range(4000):
        rt.put(f"exp_{i}", f"val_{i}", ttl=1.0, now=base_t + i * 0.01)
    max_shard = max(len(sh.entries) for sh in rt.shards)
    audits = rt.audit_count()
    ok = (max_shard <= 64) and (audits <= 128)
    return ok, {"max_shard_entries": max_shard, "audit_count": audits}


def audit_pool() -> tuple[bool, dict]:
    rt = ServiceRuntime(pool_size=6)
    leaks = 0
    ok_calls = 0

    def handler(conn_id, payload):
        if payload.get("bad"):
            raise ValueError("malformed payload")
        return {"conn": conn_id, "v": payload["v"]}

    for i in range(120):
        try:
            r = rt.execute_with_conn({"bad": (i % 2 == 0), "v": i}, handler)
            if r["v"] == i:
                ok_calls += 1
        except ValueError:
            pass
        except TimeoutError:
            leaks += 1
    avail = rt.pool_available()
    ok = (leaks == 0) and (ok_calls == 60) and (avail == 6)
    return ok, {"ok_calls": ok_calls, "timeouts": leaks, "available": avail}


def audit_singleflight() -> tuple[bool, dict]:
    rt = ServiceRuntime(num_shards=4, max_entries_per_shard=128)
    cold_key = "cold_hot_item"
    cold_shard = rt.shard_of(cold_key)
    # Find another key on the SAME shard to verify non-blocking read during slow load
    warm_key = None
    for i in range(500):
        cand = f"warm_{i}"
        if rt.shard_of(cand) == cold_shard and cand != cold_key:
            warm_key = cand
            break
    rt.put(warm_key, "warm_val", ttl=60.0)

    loads = 0
    load_lock = threading.Lock()
    entered_loader = threading.Event()
    release_loader = threading.Event()
    results = []
    barrier = threading.Barrier(12)

    def slow_loader(k):
        nonlocal loads
        with load_lock:
            loads += 1
        entered_loader.set()
        release_loader.wait(timeout=1.0)
        return f"loaded:{k}"

    def reader():
        barrier.wait(timeout=1.0)
        results.append(rt.get_or_load(cold_key, slow_loader, ttl=60.0))

    threads = [threading.Thread(target=reader) for _ in range(12)]
    for t in threads:
        t.start()

    entered_loader.wait(timeout=1.0)
    t0 = time.perf_counter()
    warm_res = [None]

    def read_warm():
        warm_res[0] = rt.get(warm_key)

    wt = threading.Thread(target=read_warm)
    wt.start()
    wt.join(timeout=0.05)
    warm_blocked = wt.is_alive()
    warm_ms = (time.perf_counter() - t0) * 1000.0
    release_loader.set()
    wt.join(timeout=1.0)
    for t in threads:
        t.join(timeout=1.0)

    ok = (loads == 1) and (len(results) == 12) and all(x == f"loaded:{cold_key}" for x in results) and (not warm_blocked) and (warm_res[0] == "warm_val")
    return ok, {"loads": loads, "results": len(results), "warm_blocked": warm_blocked, "warm_ms": round(warm_ms, 3)}


def audit_reload() -> tuple[bool, dict]:
    rt = ServiceRuntime()
    stop = threading.Event()
    torn = 0
    reads = 0

    def writer():
        for v in range(2, 82):
            w_p = round((v % 10) / 10.0, 2)
            w_c = round(1.0 - w_p, 2)
            rt.reload_config(v, {"primary": w_p, "canary": w_c}, v * 100)
        stop.set()

    def reader():
        nonlocal torn, reads
        while not stop.is_set():
            ver, w, rl = rt.read_config_snapshot()
            reads += 1
            if ver == 1:
                if rl != 1000 or abs(sum(w.values()) - 1.0) > 1e-9:
                    torn += 1
            else:
                want_p = round((ver % 10) / 10.0, 2)
                if rl != ver * 100 or abs(sum(w.values()) - 1.0) > 1e-9 or abs(w.get("primary", -1.0) - want_p) > 1e-9:
                    torn += 1

    wt = threading.Thread(target=writer)
    rts = [threading.Thread(target=reader) for _ in range(3)]
    for t in rts:
        t.start()
    wt.start()
    wt.join(timeout=2.0)
    stop.set()
    for t in rts:
        t.join(timeout=1.0)
    ok = (torn == 0) and (reads > 0) and (rt.read_config_snapshot()[0] == 81)
    return ok, {"torn_reads": torn, "reads": reads}


def _run_suites(suite: str):
    names = ["deadlock", "memory", "pool", "singleflight", "reload"] if suite == "all" else [suite]
    fn_map = {
        "deadlock": ("deadlock_free", audit_deadlock),
        "memory": ("bounded_memory", audit_memory),
        "pool": ("pool_leak_free", audit_pool),
        "singleflight": ("singleflight_ok", audit_singleflight),
        "reload": ("atomic_reload_ok", audit_reload),
    }
    flags = {
        "deadlock_free": True,
        "bounded_memory": True,
        "pool_leak_free": True,
        "singleflight_ok": True,
        "atomic_reload_ok": True,
    }
    details = {}
    all_ok = True
    for name in names:
        key, fn = fn_map[name]
        ok, det = fn()
        flags[key] = ok
        details[name] = det
        if not ok:
            all_ok = False
    return all_ok, flags, details


def _invalid():
    print('{"ok":false,"error":"INVALID"}')
    return 1


def run_cli(argv) -> int:
    if len(argv) == 1 and argv[0] == "bench":
        t0 = time.perf_counter()
        all_ok, flags, _details = _run_suites("all")
        sec = time.perf_counter() - t0
        chk = _fnv1a64_hex(
            f"{int(all_ok)}|{int(flags['deadlock_free'])}|{int(flags['bounded_memory'])}|"
            f"{int(flags['pool_leak_free'])}|{int(flags['singleflight_ok'])}|{int(flags['atomic_reload_ok'])}".encode("ascii")
        )
        print(json.dumps({
            "ok": all_ok,
            **flags,
            "checksum": chk,
            "seconds": round(sec, 6),
            "peak_rss_bytes": _peak_rss_bytes(),
        }))
        return 0 if all_ok else 1

    if len(argv) == 3 and argv[0] == "audit" and argv[1] == "--suite":
        suite = argv[2]
        if suite not in ("all", "deadlock", "memory", "pool", "singleflight", "reload"):
            return _invalid()
        all_ok, flags, details = _run_suites(suite)
        print(json.dumps({
            "op": "audit",
            "ok": all_ok,
            "suite": suite,
            **flags,
            "details": details,
        }))
        return 0 if all_ok else 1

    return _invalid()
