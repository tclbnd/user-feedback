import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "percolator"


class TestBasic(unittest.TestCase):
    def test_simple_transfer(self):
        lines = [
            "INIT 4 10",
            "PUT_INIT a0 100",
            "PUT_INIT a1 100",
            "BEGIN t1",
            "SET t1 a0 70",
            "SET t1 a1 130",
            "COMMIT t1 a0",
            "AUDIT_SUM a 2",
        ]
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "basic.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, check=True)
            outs = [json.loads(x) for x in r.stdout.strip().splitlines()]
            self.assertTrue(outs[-2]["ok"])
            self.assertEqual(outs[-1]["sum"], 200)


if __name__ == "__main__":
    unittest.main()
