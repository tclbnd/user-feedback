import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "mincostflow"


class TestBasic(unittest.TestCase):
    def test_small_positive_flow(self):
        lines = [
            "GRAPH 4 5",
            "0 1 4 2",
            "0 2 2 1",
            "1 2 2 1",
            "1 3 3 3",
            "2 3 5 2",
            "SOLVE 0 3 4",
        ]
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "basic.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, check=True)
            out = json.loads(r.stdout.strip())
            self.assertTrue(out["ok"] and out["conserved"])
            self.assertEqual(out["flow"], 4)
            self.assertEqual(out["cost"], 16)


if __name__ == "__main__":
    unittest.main()
