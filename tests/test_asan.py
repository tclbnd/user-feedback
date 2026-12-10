import json
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path("./mvccwal_asan").resolve()


class TestAsan(unittest.TestCase):
    def test_basic_asan(self):
        ops = """
BEGIN 1
PUT 1 k1 v1
COMMIT 1
SNAP_OPEN 1
BEGIN 2
PUT 2 k1 v2
COMMIT 2
SNAP_GET 1 k1
GET 0 k1
SNAP_CLOSE 1
DUMP
"""
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "db"
            f = Path(td) / "ops.txt"
            f.write_text(ops, encoding="utf-8")
            r = subprocess.run([str(BIN), "script", str(db), str(f)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stderr, "")
            lines = [json.loads(x) for x in r.stdout.strip().splitlines()]
            self.assertEqual(lines[-1]["count"], 1)


if __name__ == "__main__":
    unittest.main()
