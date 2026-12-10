import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestBasic(unittest.TestCase):
    def test_tiny_collinear_chain(self):
        g = """ANCHOR 0
KERNEL NONE
MAX_ITERS 25
VERTEX 0 0.0 0.0 0.0
VERTEX 1 1.05 0.0 0.0
VERTEX 2 2.10 0.0 0.0
EDGE 0 1 1.0 0.0 0.0 100 0 0 100 0 100
EDGE 1 2 1.0 0.0 0.0 100 0 0 100 0 100
EDGE 0 2 2.0 0.0 0.0 100 0 0 100 0 100
"""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "g.txt"
            p.write_text(g, encoding="utf-8")
            r = subprocess.run([str(ROOT / "posegraph"), "solve", str(p)], capture_output=True, text=True, check=True)
            j = json.loads(r.stdout.strip())
            self.assertTrue(j["ok"])
            self.assertLess(j["chi2_final"], 1e-4)


if __name__ == "__main__":
    unittest.main()
