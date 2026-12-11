#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "edmonds"


def run_solve(graph_text: str, expect_rc: int = 0):
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write(graph_text)
        gp = Path(f.name)
    try:
        r = subprocess.run([str(BIN), "solve", str(gp)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert r.returncode == expect_rc, f"rc={r.returncode} want={expect_rc} out={r.stdout} err={r.stderr}"
        return json.loads(r.stdout.strip().splitlines()[-1])
    finally:
        gp.unlink(missing_ok=True)


def test_blossom_and_barrier():
    # Odd 5-cycle + stem vertex 5 attached to 0: max matching = 3, barrier = []
    g1 = "GRAPH 6 6\nE 0 1\nE 1 2\nE 2 3\nE 3 4\nE 4 0\nE 0 5\n"
    r1 = run_solve(g1)
    assert r1["ok"] is True and r1["matching_size"] == 3 and r1["certified"] is True, r1

    # Three triangles attached to a single central hub 0 (10 vertices total):
    # Remove barrier [0] -> 3 odd triangles (size 3 each) -> odd=3 -> 2*M = 10 + 1 - 3 = 8 -> M = 4!
    g2 = (
        "GRAPH 10 12\n"
        "E 1 2\nE 2 3\nE 3 1\nE 0 1\n"
        "E 4 5\nE 5 6\nE 6 4\nE 0 4\n"
        "E 7 8\nE 8 9\nE 9 7\nE 0 7\n"
    )
    r2 = run_solve(g2)
    assert r2["ok"] is True and r2["matching_size"] == 4 and r2["certified"] is True, r2
    assert 2 * r2["matching_size"] == 10 + len(r2["barrier"]) - r2["odd_components"], r2


if __name__ == "__main__":
    test_blossom_and_barrier()
    print("basic tests passed")
