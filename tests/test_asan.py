import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "mincostflow_asan"


class TestAsan(unittest.TestCase):
    def test_negative_edges_and_negative_cycle_asan(self):
        lines = [
            "GRAPH 4 4",
            "0 1 5 -10",
            "1 3 5 3",
            "0 2 5 2",
            "2 3 5 1",
            "SOLVE 0 3 -1",
            "GRAPH 3 3",
            "0 1 5 -2",
            "1 2 5 -2",
            "2 0 5 -2",
            "SOLVE 0 2 -1",
        ]
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "asan.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, check=True)
            self.assertNotIn("AddressSanitizer", r.stderr)
            self.assertNotIn("UndefinedBehaviorSanitizer", r.stderr)
            outs = [json.loads(x) for x in r.stdout.strip().splitlines()]
            self.assertTrue(outs[0]["ok"] and outs[0]["flow"] == 10 and outs[0]["cost"] == -20)
            self.assertFalse(outs[1]["ok"])
            self.assertEqual(outs[1]["error"], "NEGATIVE_CYCLE")


if __name__ == "__main__":
    unittest.main()
