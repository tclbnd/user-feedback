import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "domtree"


def run_case(lines):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "case.txt"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"rc={r.returncode} out={r.stdout} err={r.stderr}"
        return [json.loads(line) for line in r.stdout.strip().splitlines() if line.strip()]


def test_small_diamond():
    out = run_case([
        "GRAPH 5 0",
        "EDGE 0 1",
        "EDGE 0 2",
        "EDGE 1 3",
        "EDGE 2 3",
        "EDGE 3 4",
        "QUERY",
    ])[0]
    assert out["reachable"] == 5
    assert out["idom"] == [0, 0, 0, 0, 3], out
    assert out["df"] == [[], [3], [3], [], []], out
    assert out["natural_loops"] == 0
    assert out["irreducible_sccs"] == 0


if __name__ == "__main__":
    test_small_diamond()
    print("test_basic OK")
