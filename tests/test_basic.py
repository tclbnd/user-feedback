#!/usr/bin/env python3
"""Basic functional tests for N285 (quiccong)."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "quiccong"


def run_sim(script: str, expect_rc: int = 0):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "t.txt"
        p.write_text(script, encoding="utf-8")
        r = subprocess.run([str(BIN), "sim", str(p)], capture_output=True, text=True, timeout=20)
        assert r.returncode == expect_rc, (r.returncode, r.stdout, r.stderr)
        return [json.loads(line) for line in r.stdout.strip().splitlines() if line.strip()]


def main():
    # 1. Slow start & RTT initialization
    outs = run_sim("""
CONFIG 1200 10 25 333
SEND 0 0 1200 1
SEND 0 1 1200 1
ACK 40 1 5 1
STAT 40
""")
    assert len(outs) == 1
    s = outs[0]
    assert s["ok"] is True
    assert s["cwnd"] == 14400
    assert s["bytes_in_flight"] == 0
    assert abs(s["smoothed_rtt_ms"] - 40.0) < 1e-2
    assert abs(s["rttvar_ms"] - 20.0) < 1e-2
    assert s["acked_pkts"] == 2 and s["lost_pkts"] == 0

    # 2. Packet threshold loss (pn 0 lost when pn 3 is acked)
    outs2 = run_sim("""
CONFIG 1200 10 25 100
SEND 0 0 1200 1
SEND 1 1 1200 1
SEND 2 2 1200 1
SEND 3 3 1200 1
ACK 50 3 0 2
STAT 50
""")
    s2 = outs2[0]
    assert s2["acked_pkts"] == 3 and s2["lost_pkts"] == 1
    assert s2["congestion_events"] == 1
    assert s2["cwnd"] == 8400  # floor(12000 * 0.7)

    # 3. Invalid time rollback
    bad = run_sim("SEND 10 0 1200 1\nSEND 5 1 1200 1\n", expect_rc=1)
    assert bad[0]["ok"] is False and bad[0]["error"] == "INVALID"

    print("test_basic ok")


if __name__ == "__main__":
    main()
