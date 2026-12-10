import os
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = os.environ.get("CHROUTE_BIN", str(ROOT / "chroute"))


class BasicRouteTest(unittest.TestCase):
    def test_simple_example(self):
        res = subprocess.run(
            [BIN, "run", str(ROOT / "examples/simple.ops")],
            capture_output=True,
            text=True,
            check=True,
        )
        lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
        self.assertTrue(lines[0].startswith("BUILD nodes=5 base_edges=8"))
        self.assertIn("DIST 0 4 27", lines)
        self.assertIn("PATH 0 4 27 5 0 1 2 3 4", lines)
        self.assertIn("DIST 4 0 INF", lines)
        self.assertTrue(lines[-1].startswith("STATS queries=3 updates=0"))


if __name__ == "__main__":
    unittest.main()
