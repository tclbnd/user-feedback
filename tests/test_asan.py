#!/usr/bin/env python3
"""ASan / UBSan smoke test."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    bin_path = ROOT / "raftlog_asan"
    events = [
        {"op": "init", "nodes": 3},
        {"op": "start_election", "node": 0},
        {"op": "deliver_all", "max_steps": 100},
        {"op": "propose", "node": 0, "cmd": "PUT x 42"},
        {"op": "replicate", "node": 0},
        {"op": "deliver_all", "max_steps": 100},
        {"op": "replicate", "node": 0},
        {"op": "deliver_all", "max_steps": 100},
        {"op": "tick_apply"},
    ]
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "asan.jsonl"
        p.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
        r = subprocess.run([str(bin_path), "simulate", str(p)], cwd=ROOT, capture_output=True, text=True)
        assert r.returncode == 0, f"rc={r.returncode} out={r.stdout} err={r.stderr}"
        out = json.loads(r.stdout.strip().splitlines()[-1])
        assert out["ok"] is True
    print("test_asan OK")


if __name__ == "__main__":
    main()
