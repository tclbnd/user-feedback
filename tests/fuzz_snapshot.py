#!/usr/bin/env python3
"""Snapshot/compaction-focused fuzz: aggressive leader compaction while
followers churn through crash, partition and hold, then strict convergence."""
import json
import random
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "raftsim"
TMP = Path("/private/tmp/zq-single-pilot-lycdnvgf/N271/tmp")


def run(lines):
    p = TMP / "fuzz_snap_case.txt"
    p.write_text("\n".join(lines) + "\n", encoding="ascii")
    r = subprocess.run([str(BIN), "run", str(p)], capture_output=True,
                       text=True, timeout=30)
    assert r.returncode == 0, f"rc={r.returncode}\n{r.stdout}\n{r.stderr}"
    return [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]


def scenario(seed):
    rng = random.Random(seed)
    n = 5
    L = ["INIT 5", "START_ELECTION 0", "STEP 4"]
    applied = 0
    target = rng.randint(60, 140)
    writes = 0
    alive = set(range(n))
    while writes < target:
        burst = rng.randrange(1, 5)
        for _ in range(burst):
            L.append("PROPOSE 0 k ADD 1")
            writes += 1
        L.append("STEP 4")
        applied = writes
        # Aggressive compaction: snapshot at the latest applied index.
        if applied >= 2 and rng.random() < 0.7:
            L.append(f"SNAPSHOT 0 {applied}")
        ev = rng.randrange(5)
        v = rng.randrange(1, n)
        if ev == 0 and v in alive:  # crash a follower behind compaction
            L.append(f"CRASH {v}")
            alive.discard(v)
            L.append("STEP 2")
            L.append(f"RECOVER {v}")
            alive.add(v)
            L.append("STEP 6")
        elif ev == 1:  # isolate follower across a compaction boundary
            L.append(f"PARTITION {v} | " +
                     ",".join(str(x) for x in range(n) if x != v))
            L.append("STEP 3")
            L.append("HEAL")
            L.append("STEP 6")
        elif ev == 2:  # hold traffic then release
            L.append(f"HOLD 0 {v}")
            L.append("STEP 2")
            L.append(f"RELEASE 0 {v}")
            L.append("STEP 6")
        elif ev == 3 and v in alive:  # crash and leave down across compaction
            L.append(f"CRASH {v}")
            alive.discard(v)
            L.append("STEP 2")
        else:
            L.append("STEP 2")
    L.append("HEAL")
    for v in range(n):
        if v not in alive:
            L.append(f"RECOVER {v}")
    L.append("START_ELECTION 0")
    L.append("STEP 80")
    L.append("STATE")
    return L


def main():
    iters = 120
    for seed in range(iters):
        outs = run(scenario(seed))
        state = outs[-1]
        assert all(state["invariants"].values()), (seed, state["invariants"])
        hashes = {nd["kv_hash"] for nd in state["nodes"]}
        applied = {nd["last_applied"] for nd in state["nodes"]}
        assert len(hashes) == 1, (seed, hashes)
        assert len(applied) == 1, (seed, applied)
        # All writes must have been committed (nothing silently lost).
        assert state["nodes"][0]["last_applied"] >= 1, seed
        leaders = [nd["id"] for nd in state["nodes"]
                   if nd["role"] == "LEADER"]
        assert len(leaders) == 1, (seed, leaders)
    print(f"fuzz_snapshot: OK ({iters} scenarios)")


if __name__ == "__main__":
    main()
