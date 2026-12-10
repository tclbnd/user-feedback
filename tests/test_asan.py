import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestAsan(unittest.TestCase):
    def test_asan_tiny_chain(self):
        g = """ANCHOR 0
VERTEX 0 0.0 0.0 0.0
VERTEX 1 1.1 0.0 0.0
EDGE 0 1 1.0 0.0 0.0 50 0 0 50 0 50
"""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "g.txt"
            p.write_text(g, encoding="utf-8")
            r = subprocess.run([str(ROOT / "posegraph_asan"), "solve", str(p)], capture_output=True, text=True, check=True)
            self.assertTrue(json.loads(r.stdout.strip())["ok"])


if __name__ == "__main__":
    unittest.main()
