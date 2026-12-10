import json
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def invoke(binary, operations):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "routes.ops"
        path.write_text(operations, encoding="utf-8")
        return subprocess.run(
            [str(ROOT / binary), "run", str(path)],
            text=True, capture_output=True, timeout=10,
        )


class Routing(unittest.TestCase):
    def test_parallel_paths_and_exact_target(self):
        result = invoke("mincostflow", """NODES 3
ADD 7 0 1 0 3 2
ADD 2 0 1 0 4 4
ADD 9 1 2 0 5 1
MAX 0 2
TARGET 0 2 2
TARGET 0 2 6
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([json.loads(line) for line in result.stdout.splitlines()], [
            {"feasible": True, "flow": 5, "cost": 19, "edge_flows": [[2, 2], [7, 3], [9, 5]]},
            {"feasible": True, "flow": 2, "cost": 6, "edge_flows": [[2, 0], [7, 2], [9, 2]]},
            {"feasible": False},
        ])

    def test_terminal_quotas_and_id_reuse(self):
        result = invoke("mincostflow", """NODES 4
SOURCE 0 1
SOURCE 1 3
SINK 3 3
ADD 9 0 3 0 3 1
ADD 8 1 3 0 3 2
MAX
DEL 9
ADD 9 2 3 0 2 0
TARGET 2 3 1
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(rows, [
            {"feasible": True, "flow": 3, "cost": 5, "edge_flows": [[8, 2], [9, 1]],
             "sources": [[0, 1], [1, 2]], "sinks": [[3, 3]]},
            {"feasible": True, "flow": 1, "cost": 0, "edge_flows": [[8, 0], [9, 1]]},
        ])
