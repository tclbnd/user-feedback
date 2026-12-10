#!/usr/bin/env python3
"""Emit a large `run` script: 8 replicas, 40k ops, chaotic delivery orders."""
import random
import sys
from pathlib import Path


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else ".tmp/perf_case.txt")
    total = int(sys.argv[2]) if len(sys.argv) > 2 else 40000
    reps = 8
    rng = random.Random(12345)
    lines = [f"INIT {reps}"]
    lens = [0] * reps
    ops = 0
    while ops < total:
        r = rng.randrange(reps)
        if lens[r] == 0 or rng.random() < 0.6:
            k = rng.randint(1, 4)
            if ops + k > total:
                k = total - ops
            pos = rng.randint(0, lens[r])
            word = "".join(chr(ord("a") + rng.randrange(26)) for _ in range(k))
            lines.append(f"LOCAL_INS {r} {pos} {word}")
            lens[r] += k
            ops += k
        else:
            k = rng.randint(1, min(3, lens[r]))
            pos = rng.randint(0, lens[r] - k)
            lines.append(f"LOCAL_DEL {r} {pos} {k}")
            lens[r] -= k
            ops += k
    lines.append("SYNC_ALL SHUFFLE 2024")
    lines.append("SYNC_ALL REV")
    lines.append("SYNC_ALL SHUFFLE 99")
    for r in range(reps):
        lines.append(f"TEXT {r}")
    lines.append("CONVERGED")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="ascii")
    print(out)


if __name__ == "__main__":
    main()