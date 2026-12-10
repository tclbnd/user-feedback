#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run_trace(lines, binary="htbqos", expect_rc=0):
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="ascii") as f:
        f.write("\n".join(lines) + "\n")
        path = Path(f.name)
    try:
        r = subprocess.run([str(ROOT / binary), "run", str(path)], capture_output=True, text=True, timeout=15)
        assert r.returncode == expect_rc, f"rc={r.returncode} want={expect_rc} out={r.stdout} err={r.stderr}"
        return [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
    finally:
        path.unlink(missing_ok=True)


def test_equal_size_two_tenants():
    lines = [
        "NODE 0 -1 200000 200000 4000 0 1 0",
        "NODE 1 0 100000 100000 2000 0 1 65536",
        "NODE 2 0 100000 100000 2000 0 1 65536",
    ]
    for i in range(1, 21):
        lines.append(f"PKT 0 1 1000 {i}")
        lines.append(f"PKT 0 2 1000 {i}")
    lines.append("FINISH")
    outs = run_trace(lines)
    d = outs[0]
    assert d["total_sent_pkts"] == 40 and d["total_dropped_pkts"] == 0 and d["in_order"] is True
    by_id = {n["id"]: n for n in d["nodes"]}
    assert by_id[1]["sent_bytes"] == 20000 and by_id[2]["sent_bytes"] == 20000
    assert by_id[0]["sent_bytes"] == 40000


def test_tail_drop_accounting():
    lines = [
        "NODE 0 -1 10000 10000 2000 0 1 0",
        "NODE 1 0 10000 10000 2000 0 1 3000",
        "PKT 0 1 1000 1",
        "PKT 0 1 1000 2",
        "PKT 0 1 1000 3",
        "PKT 0 1 1000 4",
        "PKT 0 1 1000 5",
        "PKT 0 1 1000 6",
        "PKT 0 1 1000 7",
        "PKT 0 1 1000 8",
        "FINISH",
    ]
    outs = run_trace(lines)
    d = outs[0]
    assert d["total_sent_pkts"] + d["total_dropped_pkts"] == 8
    assert d["total_dropped_pkts"] >= 1 and d["in_order"] is True


if __name__ == "__main__":
    test_equal_size_two_tenants()
    test_tail_drop_accounting()
    print("test_basic: OK")
