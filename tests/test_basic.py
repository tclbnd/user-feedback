#!/usr/bin/env python3
"""Basic smoke tests for normal (non-faulty) Raft consensus."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run_sim(events):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "basic.jsonl"
        p.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
        r = subprocess.run([str(ROOT / "raftlog"), "simulate", str(p)], cwd=ROOT, capture_output=True, text=True)
        assert r.returncode == 0, f"rc={r.returncode} out={r.stdout} err={r.stderr}"
        return json.loads(r.stdout.strip().splitlines()[-1])


def main():
    events = [
        {"op": "init", "nodes": 3},
        {"op": "start_election", "node": 0},
        {"op": "deliver_all", "max_steps": 100},
        {"op": "propose", "node": 0, "cmd": "PUT alpha 1"},
        {"op": "propose", "node": 0, "cmd": "PUT beta 2"},
        {"op": "replicate", "node": 0},
        {"op": "deliver_all", "max_steps": 100},
        {"op": "replicate", "node": 0},
        {"op": "deliver_all", "max_steps": 100},
        {"op": "tick_apply"},
    ]
    res = run_sim(events)
    assert res["ok"] is True
    assert res["nodes"] == 3
    assert all(res["safety"].values()), res["safety"]
    hashes = {ns["kv_hash"] for ns in res["node_states"]}
    assert len(hashes) == 1, res["node_states"]
    assert all(ns["commit_index"] == 2 and ns["last_applied"] == 2 for ns in res["node_states"]), res["node_states"]

    # Invalid argument test
    bad = subprocess.run([str(ROOT / "raftlog"), "unknown"], cwd=ROOT, capture_output=True, text=True)
    assert bad.returncode == 1
    assert json.loads(bad.stdout.strip()) == {"ok": False, "error": "INVALID"}
    print("test_basic OK")


if __name__ == "__main__":
    main()
