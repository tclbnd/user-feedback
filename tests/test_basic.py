import json
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


def replay(executable, ops):
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "graph.ops"
        file.write_text(ops, encoding="ascii")
        return subprocess.run(
            [str(ROOT / executable), "run", str(file)],
            cwd=ROOT, capture_output=True, text=True, check=True, timeout=10,
        )


class FileReplay(unittest.TestCase):
    def test_one_route_with_both_budgets_exact(self):
        run = replay("rcspgraph", """GRAPH 4
ADD_EDGE 20 0 1 3 1 3
ADD_EDGE 21 1 3 4 1 1
QUERY_RCSP 0 3 2 4
QUERY_FRONTIER 0 3 2 4
""")
        self.assertEqual([json.loads(line) for line in run.stdout.splitlines()], [
            {"op": "rcsp", "found": True, "cost": 7, "res1": 2, "res2": 4,
             "path": [0, 1, 3]},
            {"op": "frontier", "frontier": [[7, 2, 4]]},
        ])

    def test_direction_and_isolated_vertex(self):
        run = replay("rcspgraph", """# one directed arc
GRAPH 3
ADD_EDGE 0 0 1 2 3 4
QUERY_RCSP 1 0 9 9
QUERY_FRONTIER 0 2 9 9
QUERY_RCSP 2 2 0 0
""")
        self.assertEqual([json.loads(line) for line in run.stdout.splitlines()], [
            {"op": "rcsp", "found": False},
            {"op": "frontier", "frontier": []},
            {"op": "rcsp", "found": True, "cost": 0, "res1": 0, "res2": 0,
             "path": [2]},
        ])
