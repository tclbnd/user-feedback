import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "bptwal"


class TestBasic(unittest.TestCase):
    def test_basic_tx_put_get_range(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "db"
            lines = [
                f"OPEN {db} 8",
                "TX_BEGIN 1",
                "TX_PUT 1 10 100",
                "TX_PUT 1 20 200",
                "TX_PUT 1 15 150",
                "TX_COMMIT 1",
                "GET 15",
                "RANGE 10 20 10",
            ]
            p = Path(td) / "basic.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, check=True)
            outs = [json.loads(x) for x in r.stdout.strip().splitlines()]
            self.assertTrue(outs[-2]["found"] and outs[-2]["value"] == 150)
            self.assertEqual(outs[-1]["items"], [[10, 100], [15, 150], [20, 200]])


if __name__ == "__main__":
    unittest.main()
