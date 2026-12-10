import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "compactgc"


def run_ops(lines):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "ops.txt"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=20)
        assert r.returncode == 0, f"rc={r.returncode}\nstderr={r.stderr}\nstdout={r.stdout}"
        return [json.loads(line) for line in r.stdout.splitlines() if line.strip()]


def last_stats(out):
    return [x for x in out if x.get("op") == "stats"][-1]


def test_incremental_barrier_race_and_cycles():
    out = run_ops([
        "INIT 8192",
        "ALLOC P 128 2 101",
        "ALLOC Q 128 1 202",
        "SET_FIELD P 0 Q",
        "ROOT_DEL Q",
        "GC_START",
        "GC_STEP 1",
        "ALLOC C 128 1 303",
        "WEAK_NEW wC C",
        "SET_FIELD P 1 C",
        "ROOT_DEL C",
        "GC_STEP 100",
        "CHECK P",
        "WEAK_GET wC",
        "STATS",
    ])
    check = [x for x in out if x.get("op") == "check"][0]
    weak = [x for x in out if x.get("op") == "weak_get"][0]
    st = last_stats(out)
    assert check["alive"] and check["tag"] == 101 and check["child_tags"] == [202, 303], check
    assert weak["alive"] and weak["tag"] == 303 and weak["addr"] == check["addr"] + 256, weak
    assert st["live_objects"] == 3
    assert st["dangling_refs"] == 0 and st["corrupted_payloads"] == 0
    assert st["compactions"] == 1 and st["pinned_moves"] == 0


def test_weak_cleared_before_address_reuse():
    out = run_ops([
        "INIT 4096",
        "ALLOC A 64 0 11",
        "WEAK_NEW w A",
        "ROOT_DEL A",
        "GC_FULL",
        "WEAK_GET w",
        "ALLOC B 64 0 22",
        "WEAK_GET w",
        "CHECK B",
        "STATS",
    ])
    weaks = [x for x in out if x.get("op") == "weak_get"]
    check = [x for x in out if x.get("op") == "check"][0]
    st = last_stats(out)
    assert all(x["alive"] is False and x["addr"] == -1 for x in weaks), weaks
    assert check["alive"] and check["tag"] == 22 and check["addr"] == 0
    assert st["dangling_refs"] == 0 and st["corrupted_payloads"] == 0


def test_scattered_pins_compaction_and_large_block():
    lines = ["INIT 16384"]
    # Sequential 128-byte objects. Pin a scattered subset at their original addresses.
    for i in range(48):
        lines.append(f"ALLOC o{i} 128 2 {1000 + i}")
    pinned = [1, 4, 7, 12, 19, 27, 33, 41, 46]
    for i in pinned:
        lines.append(f"PIN o{i}")
    # Keep a chain/container alive through every compaction.
    lines += [
        "ALLOC root 256 2 999",
        "SET_FIELD root 0 o0",
        "SET_FIELD root 1 o47",
        "GC_FULL",
        "GC_FULL",
        "CHECK root",
    ]
    for i in pinned:
        lines.append(f"CHECK o{i}")
    lines.append("STATS")
    out = run_ops(lines)
    checks = {x["root"]: x for x in out if x.get("op") == "check"}
    allocs = {x["root"]: x for x in out if x.get("op") == "alloc"}
    st = last_stats(out)
    assert checks["root"]["alive"] and checks["root"]["child_tags"] == [1000, 1047]
    for i in pinned:
        before = allocs[f"o{i}"]["addr"]
        after = checks[f"o{i}"]
        assert after["alive"] and after["pinned"] is True, (i, after)
        assert after["addr"] == before, (i, before, after["addr"])
    assert st["pinned_moves"] == 0 and st["dangling_refs"] == 0
    assert st["corrupted_payloads"] == 0 and st["compactions"] >= 1
    # After one compaction all 49 objects are reachable: 48 roots o* plus root.
    assert st["live_objects"] == 49, st
    # A 4 KiB request must succeed in the compacted heap.
    out2 = run_ops(lines + [
        "ALLOC big 4096 0 777",
        "CHECK big",
        "STATS",
    ])
    alloc = [x for x in out2 if x.get("op") == "alloc" and x.get("root") == "big"][-1]
    check = [x for x in out2 if x.get("op") == "check" and x.get("root") == "big"][-1]
    st2 = last_stats(out2)
    assert alloc["ok"] and check["alive"] and check["size"] >= 4096, (alloc, check)
    assert st2["dangling_refs"] == 0 and st2["corrupted_payloads"] == 0


def test_benchmark_contract():
    r = subprocess.run([str(BIN), "bench"], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, f"rc={r.returncode} stderr={r.stderr}"
    st = json.loads(r.stdout.strip().splitlines()[-1])
    assert st["ok"] is True, st
    assert st["ops"] == 80000, st
    assert st["dangling_refs"] == 0 and st["corrupted_payloads"] == 0
    assert st["pinned_moves"] == 0 and st["oom_false_positives"] == 0, st
    assert st["seconds"] <= 0.55, st
    assert st["peak_rss_bytes"] <= 64 * 1024 * 1024, st


if __name__ == "__main__":
    test_incremental_barrier_race_and_cycles()
    test_weak_cleared_before_address_reuse()
    test_scattered_pins_compaction_and_large_block()
    test_benchmark_contract()
    print("test_regression OK")
