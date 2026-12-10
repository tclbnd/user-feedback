#!/usr/bin/env python3
"""Randomized differential fuzz: same operations, pathological delivery orders.

For each seed two scripts share an identical operation log:
  * chaos: per-replica random delivery order with duplicates, so deletes can
    arrive before their inserts and children before their parents;
  * fwd: every operation in registration order (the reference).
All chaos replicas must converge and match the reference text byte for byte.
"""
import json
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = Path(os.environ.get("CRDT_BIN", ROOT / "crdttext"))
TMP = ROOT / ".tmp"


def gen(seed, n_ops=180, replicas=4):
    rng = random.Random(seed)
    lines = [f"INIT {replicas}"]
    lens = [0] * replicas
    op = 0
    log = []
    while op < n_ops:
        r = rng.randrange(replicas)
        if lens[r] == 0 or rng.random() < 0.62:
            k = rng.randint(1, 4)
            if op + k > n_ops:
                k = n_ops - op
            pos = rng.randint(0, lens[r])
            word = "".join(rng.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(k))
            lines.append(f"LOCAL_INS {r} {pos} {word}")
            lens[r] += k
            log.append((op + 1, op + k))
            op += k
        else:
            k = rng.randint(1, min(3, lens[r]))
            pos = rng.randint(0, lens[r] - k)
            lines.append(f"LOCAL_DEL {r} {pos} {k}")
            lens[r] -= k
            log.append((op + 1, op + k))
            op += k

    chaos = list(lines)
    for r in range(replicas):
        stream = []
        for (a, b) in log:
            stream.extend(range(a, b + 1))
        rng.shuffle(stream)
        stream.extend(s for s in list(stream) if rng.random() < 0.15)
        rng.shuffle(stream)
        chaos.extend(f"DELIVER {s} {r}" for s in stream)
    chaos.append("CONVERGED")
    chaos.extend(f"TEXT {r}" for r in range(replicas))

    fwd = list(lines)
    for (a, b) in log:
        fwd.append(f"DELIVER_RANGE {a} {b} 0 FWD")
    fwd.append("TEXT 0")
    return chaos, fwd


def run(lines):
    TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        p = Path(td) / "case.txt"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], cwd=str(ROOT),
                           capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, f"rc={r.returncode}\n{r.stderr}"
        return [json.loads(x) for x in r.stdout.splitlines() if x.strip()]


def main():
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    for seed in range(count):
        chaos, fwd = gen(seed)
        out = run(chaos)
        conv = [o for o in out if o["op"] == "converged"][-1]
        assert conv["all_equal"] is True, (seed, conv)
        assert conv["pending_total"] == 0, (seed, conv)
        ref = run(fwd)[-1]
        assert ref["op"] == "text", ref
        for t in (o for o in out if o["op"] == "text"):
            assert t["text"] == ref["text"], (seed, t, ref)
            assert t["hash"] == ref["hash"], (seed, t, ref)
    print("fuzz tests passed")


if __name__ == "__main__":
    main()
