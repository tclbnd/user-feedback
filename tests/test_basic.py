import json
from pathlib import Path
import subprocess
import tempfile
import unittest


class Basic(unittest.TestCase):
    def test_sequential_single_key(self):
        binary = Path(__file__).resolve().parents[1] / "cowbtree"
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            ops = work / "script"
            ops.write_text("BEGIN 1\nPUT 1 alpha one\nCOMMIT 1\n"
                           "GET 0 alpha\nBEGIN 2\nPUT 2 alpha two\n"
                           "COMMIT 2\nGET 0 alpha\n")
            run = subprocess.run([binary, "script", work / "db", ops],
                                 capture_output=True, text=True, check=True)
            lines = [json.loads(line) for line in run.stdout.splitlines()]
            self.assertEqual(lines, [
                {"op": "commit", "tx": 1, "ok": True, "conflict": False},
                {"op": "get", "tx": 0, "key": "alpha", "found": True, "val": "one"},
                {"op": "commit", "tx": 2, "ok": True, "conflict": False},
                {"op": "get", "tx": 0, "key": "alpha", "found": True, "val": "two"},
            ])


if __name__ == "__main__":
    unittest.main()
