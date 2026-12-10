import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "cholldl_asan"


class TestAsan(unittest.TestCase):
    def test_asan_factor_refactor_rank1_and_invalid(self):
        lines = [
            "MATRIX 6 11",
            "0 0 5.0", "1 1 5.0", "2 2 5.0", "3 3 5.0", "4 4 5.0", "5 5 5.0",
            "0 1 -1.0", "1 2 -1.0", "2 3 -1.0", "3 4 -1.0", "4 5 -1.0",
            "FACTOR ORDER",
            "RANK1 2.0 2 0 1.0 5 -1.0",
            "SOLVE 1 2 3 4 5 6",
            "RANK1 -10.0 1 2 1.0",
            "SOLVE 1 1 1 1 1 1",
        ]
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "asan.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, check=True)
            self.assertNotIn("AddressSanitizer", r.stderr)
            self.assertNotIn("UndefinedBehaviorSanitizer", r.stderr)
            outs = [json.loads(x) for x in r.stdout.strip().splitlines()]
            self.assertTrue(outs[0]["spd"])
            self.assertTrue(outs[2]["ok"] and outs[2]["rel_res"] < 1e-11)
            self.assertFalse(outs[3]["spd"])
            self.assertEqual(outs[3]["neg"], 1)


if __name__ == "__main__":
    unittest.main()
