import json
import math
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestBasic(unittest.TestCase):
    def test_small_centered_cov_and_rank(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            mat = d / "small.bin"
            rows = [
                (1.0, 1.0, 2.0, -1.0),
                (1.0, 2.0, 4.1, -2.0),
                (1.0, 3.0, 5.9, -2.8),
                (1.0, 4.0, 8.2, -4.1),
                (1.0, 5.0, 9.8, -4.9),
            ]
            with open(mat, "wb") as fh:
                fh.write(b"CVMAT001")
                fh.write(struct.pack("<qq", len(rows), 3))
                for r in rows:
                    fh.write(struct.pack("<dddd", *r))
            spec = d / "spec.json"
            spec.write_text(json.dumps({
                "name": "basic",
                "tasks": [
                    {"op": "cov", "path": "small.bin", "shards": 1},
                    {"op": "rank", "path": "small.bin", "col_a": 0, "col_b": 1},
                    {"op": "maha", "path": "small.bin", "queries": [[3.0, 6.0, -3.0]]},
                ],
            }), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-B", str(ROOT / "covrank.py"), "audit", str(spec)],
                cwd=str(ROOT), capture_output=True, text=True, check=True,
            )
            out = json.loads(proc.stdout)["tasks"]
            self.assertTrue(all(t["ok"] for t in out))
            self.assertAlmostEqual(out[0]["mean"][0], 3.0, places=9)
            self.assertAlmostEqual(out[0]["cov"][0][0], 2.5, places=9)
            self.assertAlmostEqual(out[1]["spearman"], 1.0, places=9)
            self.assertTrue(math.isfinite(out[2]["d2"][0]))


if __name__ == "__main__":
    unittest.main()
