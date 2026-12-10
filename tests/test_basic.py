import json
import math
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "cholldl"


class TestBasic(unittest.TestCase):
    def test_small_spd_solve(self):
        # 5x5 tridiagonal SPD matrix (diag=4, offdiag=-1)
        lines = ["MATRIX 5 9"]
        for i in range(5):
            lines.append(f"{i} {i} 4.0")
            if i + 1 < 5:
                lines.append(f"{i} {i+1} -1.0")
        lines.append("FACTOR ORDER")
        lines.append("SOLVE 3 2 2 2 3")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "basic.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, check=True)
            outs = [json.loads(x) for x in r.stdout.strip().splitlines()]
            self.assertTrue(outs[0]["ok"] and outs[0]["spd"] and outs[0]["pos"] == 5)
            self.assertTrue(outs[1]["ok"] and outs[1]["rel_res"] < 1e-12)
            for xi in outs[1]["x"]:
                self.assertAlmostEqual(xi, 1.0, places=10)


if __name__ == "__main__":
    unittest.main()
