#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "edmonds_asan"


def main():
    # Petersen graph (10 vertices, 15 edges, perfect matching = 5)
    edges = []
    for i in range(5):
        edges.append((i, (i + 1) % 5))
        edges.append((i, 5 + i))
        edges.append((5 + i, 5 + (i + 2) % 5))
    gtxt = f"GRAPH 10 {len(edges)}\n" + "".join(f"E {u} {v}\n" for u, v in edges)
    with tempfile.TemporaryDirectory() as td:
        gp = Path(td) / "pet.txt"
        cp = Path(td) / "cert.json"
        gp.write_text(gtxt, encoding="utf-8")
        r = subprocess.run([str(BIN), "solve", str(gp)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "ERROR: AddressSanitizer" not in r.stderr and "runtime error:" not in r.stderr, r.stderr
        out = json.loads(r.stdout.strip().splitlines()[-1])
        assert out["matching_size"] == 5 and out["certified"] is True, out
        cp.write_text(r.stdout, encoding="utf-8")
        rv = subprocess.run([str(BIN), "verify", str(gp), str(cp)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert rv.returncode == 0, rv.stdout + rv.stderr
    print("asan tests passed")


if __name__ == "__main__":
    main()
