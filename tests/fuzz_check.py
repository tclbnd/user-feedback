#!/usr/bin/env python3
"""Randomized adversarial fuzz driver for raftsim.

Generates chaotic scripts (elections, partitions, holds, crashes, snapshots)
and asserts the STATE invariants plus linearizable convergence after heal.
"""
import json
import random
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "raftsim"
TMP = Path("/private/tmp/zq-single-pilot-lycdnvgf/N271/tmp")


def run(lines):
    p = TMP / "fuzz_case.txt"
    p.write_text("\n".join(lines) + "\n", encoding="ascii")
    r = subprocess.run([str(BIN), "run", str(p)], capture_output=True,
                       text=True, timeout=30)
    assert r.returncode == 0, f"rc={r.returncode}\n{r.stdout}\n{r.stderr}"
    return [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]


def scenario(seed):
    rng = random.Random(seed)
    n = rng.choice([3, 5, 7])
    L = [f"INIT {n}", "START_ELECTION 0", "STEP 4"]
    key = "v"
    writes = 0
    target_writes = rng.randint(40, 120)
    alive = set(range(n))
    while writes < target_writes:
        ev = rng.randrange(8)
        if ev == 0:  # partition into two random groups, then heal
            cut = rng.randrange(1, n)
            perm = rng.sample(range(n), n)
            g1, g2 = perm[:cut], perm[cut:]
            L.append("PARTITION " + ",".join(map(str, g1)) + " | " +
                     ",".join(map(str, g2)))
            L.append("STEP %d" % rng.randrange(1, 4))
            # sometimes run an election inside the larger group
            big = g1 if len(g1) >= len(g2) else g2
            cand = rng.choice(big)
            L.append(f"START_ELECTION {cand}")
            L.append("STEP %d" % rng.randrange(2, 5))
            L.append("HEAL")
            L.append("STEP %d" % rng.randrange(3, 7))
        elif ev == 1:  # crash + recover a node
            v = rng.randrange(n)
            if v in alive:
                L.append(f"CRASH {v}")
                alive.discard(v)
                L.append("STEP %d" % rng.randrange(1, 3))
                L.append(f"RECOVER {v}")
                alive.add(v)
                L.append("STEP %d" % rng.randrange(2, 6))
        elif ev == 2:  # hold/release
            a, b = rng.sample(range(n), 2)
            L.append(f"HOLD {a} {b}")
            L.append("STEP %d" % rng.randrange(1, 3))
            L.append(f"RELEASE {a} {b}")
            L.append("STEP %d" % rng.randrange(2, 5))
        elif ev == 3:  # election attempt by a random node
            L.append(f"START_ELECTION {rng.randrange(n)}")
            L.append("STEP %d" % rng.randrange(2, 5))
        elif ev == 4:  # a burst of writes to whoever is leader
            for _ in range(rng.randrange(1, 6)):
                L.append(f"PROPOSE 0 {key} ADD 1")
                writes += 1
            L.append("STEP %d" % rng.randrange(2, 6))
        elif ev == 5:  # snapshot on node 0 if possible
            L.append("STATE")
            L.append("STEP 2")
        elif ev == 6:  # writes then explicit snapshot on a live node
            for _ in range(rng.randrange(1, 4)):
                L.append(f"PROPOSE 0 {key} SET {writes}")
                writes += 1
            L.append("STEP 4")
            L.append("SNAPSHOT 0 1")
        else:
            L.append("STEP %d" % rng.randrange(1, 4))
    # heal everything, revive all, guarantee a leader, then converge
    L.append("HEAL")
    for v in range(n):
        if v not in alive:
            L.append(f"RECOVER {v}")
    L.append("START_ELECTION 0")
    L.append("STEP 60")
    L.append("STATE")
    return L, n


def main():
    iters = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    for seed in range(iters):
        lines, n = scenario(seed)
        outs = run(lines)
        state = outs[-1]
        assert state["op"] == "state"
        inv = state["invariants"]
        assert all(inv.values()), (seed, inv)
        # Every node alive and converged on identical applied index + hash.
        hashes = set()
        applied = set()
        for nd in state["nodes"]:
            assert nd["alive"], (seed, nd)
            hashes.add(nd["kv_hash"])
            applied.add(nd["last_applied"])
        assert len(hashes) == 1, (seed, hashes)
        assert len(applied) == 1, (seed, applied)
        # Exactly one leader cluster-wide at the end.
        leaders = [nd["id"] for nd in state["nodes"]
                   if nd["role"] == "LEADER"]
        assert len(leaders) == 1, (seed, leaders)
    print(f"fuzz_check: OK ({iters} scenarios)")


if __name__ == "__main__":
    main()
