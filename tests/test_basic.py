import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestBasic(unittest.TestCase):
    def test_simple_shifted_uniform(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for name, shift in [("a.bin", 0.0), ("b.bin", 1.5)]:
                with open(d / name, "wb") as fh:
                    fh.write(b"DFSM0001")
                    fh.write(struct.pack("<q", 10))
                    for i in range(10):
                        fh.write(struct.pack("<dd", 1.0, float(i) + shift))
            spec = d / "s.json"
            spec.write_text(json.dumps({
                "name": "basic",
                "tasks": [{"op": "compare", "ref": "a.bin", "cur": "b.bin", "bins": 4}],
            }), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-B", str(ROOT / "driftstat.py"), "audit", str(spec)],
                cwd=str(ROOT), capture_output=True, text=True, check=True,
            )
            r = json.loads(proc.stdout)["tasks"][0]
            self.assertTrue(r["ok"])
            self.assertAlmostEqual(r["w1"], 1.5, places=6)
            self.assertAlmostEqual(r["ks"], 0.2, places=6)


if __name__ == "__main__":
    unittest.main()
