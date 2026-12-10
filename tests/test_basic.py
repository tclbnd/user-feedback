import json
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path("./mvccwal").resolve()


class TestBasic(unittest.TestCase):
    def test_basic_commit_get_scan(self):
        ops = """
BEGIN 1
PUT 1 alpha 10
PUT 1 beta 20
PUT 1 gamma 30
COMMIT 1
GET 0 beta
SCAN 0 alpha gamma
DUMP
"""
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "db"
            f = Path(td) / "ops.txt"
            f.write_text(ops, encoding="utf-8")
            r = subprocess.run([str(BIN), "script", str(db), str(f)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            lines = [json.loads(x) for x in r.stdout.strip().splitlines()]
            self.assertEqual(lines[0]["ok"], True)
            self.assertEqual((lines[1]["found"], lines[1]["val"]), (True, "20"))
            self.assertEqual(lines[2]["rows"], [["alpha", "10"], ["beta", "20"]])
            self.assertEqual(lines[3]["count"], 3)


if __name__ == "__main__":
    unittest.main()
