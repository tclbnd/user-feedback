import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "domtree"
TMP_DIR = ROOT / ".tmp"
TMP_DIR.mkdir(exist_ok=True)
tempfile.tempdir = str(TMP_DIR)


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


def test_self_loop_root_frontier():
    out = run_case([
        "GRAPH 1 0",
        "EDGE 0 0",
        "QUERY",
    ])[0]
    assert out["reachable"] == 1
    assert out["idom"] == [0]
    assert out["df"] == [[0]], out
    assert out["natural_loop_headers"] == [0]
    assert out["natural_loops"] == 1
    assert out["irreducible_sccs"] == 0
    assert out["verified"] is True


def test_self_loop_in_nested_chain():
    out = run_case([
        "GRAPH 3 0",
        "EDGE 0 1",
        "EDGE 1 1",
        "EDGE 1 2",
        "QUERY",
    ])[0]
    assert out["idom"] == [0, 0, 1], out
    assert out["df"] == [[], [1], []], out
    assert out["natural_loop_headers"] == [1]


def test_back_edge_frontiers():
    out = run_case([
        "GRAPH 4 0",
        "EDGE 0 1",
        "EDGE 1 2",
        "EDGE 2 1",
        "EDGE 1 3",
        "QUERY",
    ])[0]
    assert out["idom"] == [0, 0, 1, 1], out
    assert out["df"] == [[], [1], [1], []], out
    assert out["natural_loop_headers"] == [1]
    assert out["irreducible_sccs"] == 0


def test_multi_entry_irreducible_scc_and_deletion():
    rows = run_case([
        "GRAPH 4 0",
        "EDGE 0 1",
        "EDGE 0 2",
        "EDGE 1 2",
        "EDGE 2 1",
        "QUERY",
        "DEL 2 1",
        "QUERY",
    ])
    first, second = rows
    assert first["reachable"] == 3
    assert first["idom"] == [0, 0, 0, -1], first
    assert first["df"] == [[], [2], [1], []], first
    assert first["natural_loop_headers"] == []
    assert first["irreducible_sccs"] == 1
    assert first["irreducible_scc_nodes"] == [[1, 2]]

    # Removing one direction breaks the SCC and the stale predecessor view
    # must not retain the deleted edge.
    assert second["reachable"] == 3
    assert second["idom"] == [0, 0, 0, -1], second
    assert second["df"] == [[], [2], [], []], second
    assert second["irreducible_sccs"] == 0


def test_deletion_makes_downstream_blocks_unreachable():
    rows = run_case([
        "GRAPH 3 0",
        "EDGE 0 1",
        "EDGE 1 2",
        "QUERY",
        "DEL 0 1",
        "QUERY",
    ])
    assert rows[0]["reachable"] == 3
    assert rows[1]["reachable"] == 1
    assert rows[1]["idom"] == [0, -1, -1]
    assert rows[1]["df"] == [[], [], []]
    assert rows[1]["natural_loops"] == 0
    assert rows[1]["irreducible_sccs"] == 0


if __name__ == "__main__":
    test_small_diamond()
    test_self_loop_root_frontier()
    test_self_loop_in_nested_chain()
    test_back_edge_frontiers()
    test_multi_entry_irreducible_scc_and_deletion()
    test_deletion_makes_downstream_blocks_unreachable()
    print("test_basic OK")
