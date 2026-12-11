#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "tensorgrad"

GRAPH = """\
INPUT x 3 2 1.0 -2.0 0.5 1.5 -1.0 0.25
LABELS y 3 0 1 0
PARAM W 2 2 0.4 -0.3 0.2 0.7
PARAM b 1 2 0.1 -0.2
PARAM g 1 2 1.2 0.8
PARAM beta 1 2 0.05 -0.05
OP h1 MATMUL x W
OP h2 ADD h1 b
OP h3 LAYERNORM h2 g beta 1e-5
OP h4 RELU h3
OP h5 ADD h4 x
OP c1 CHECKPOINT h5
OP loss SOFTMAX_CE c1 y
LOSS loss
"""


def main():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "g.tg"
        p.write_text(GRAPH, encoding="utf-8")
        r1 = subprocess.run([str(BIN), "eval", str(p)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert r1.returncode == 0, r1.stdout + r1.stderr
        o1 = json.loads(r1.stdout.strip().splitlines()[-1])
        r2 = subprocess.run([str(BIN), "eval", str(p), "--micro-batch", "2", "--checkpoint"], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert r2.returncode == 0, r2.stdout + r2.stderr
        o2 = json.loads(r2.stdout.strip().splitlines()[-1])
        assert abs(o1["loss"] - o2["loss"]) < 1e-9, (o1["loss"], o2["loss"])
        assert o2["micro_batches"] == 2 and o2["checkpoint"] is True and o2["recomputed_ops"] > 0, o2
        for k in ("W", "b", "beta", "g"):
            for a, b in zip(o1["grads"][k], o2["grads"][k]):
                assert abs(a - b) < 1e-9, (k, a, b)
    print("basic tests passed")


if __name__ == "__main__":
    main()
