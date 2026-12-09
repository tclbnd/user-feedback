import json
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path("./ringwal").resolve()


class TestBasic(unittest.TestCase):
    def test_put_get_scan_and_reopen(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "db"
            ops = Path(td) / "t.ops"
            ops.write_text(
                "PUT a 1\nPUT b 2\nPUT c 3\nDEL b\nGET a\nGET b\nSCAN a z\nCRASH_REOPEN\nGET a\nGET c\n",
                encoding="utf-8",
            )
            r = subprocess.run([str(BIN), "script", str(db), str(ops)], capture_output=True, text=True, check=False)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            lines = [json.loads(x) for x in r.stdout.strip().splitlines()]
            gets = [l for l in lines if l["op"] == "get"]
            self.assertEqual([(g["key"], g["found"], g["value"]) for g in gets], [
                ("a", True, "1"), ("b", False, None), ("a", True, "1"), ("c", True, "3"),
            ])
            scans = [l for l in lines if l["op"] == "scan"]
            self.assertEqual(scans[0]["rows"], [["a", "1"], ["c", "3"]])


if __name__ == "__main__":
    unittest.main()
