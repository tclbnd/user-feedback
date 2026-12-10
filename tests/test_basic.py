import json
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / "tsgorilla"


class Basic(unittest.TestCase):
    def test_increasing_points_survive_reopen(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            db, ops = root / "db", root / "ops"
            ops.write_text("APPEND inlet 10 1.5\nAPPEND inlet 20 2.25\nAPPEND inlet 30 4\nFLUSH\n")
            subprocess.run([BIN, "script", db, ops], check=True, timeout=10)
            ops.write_text("QUERY inlet 10 30\nQUERY unused 0 100\n")
            result = subprocess.run([BIN, "script", db, ops], check=True, capture_output=True, text=True, timeout=10)
            found, empty = map(json.loads, result.stdout.splitlines())
        self.assertEqual(found["count"], 2)
        self.assertEqual(found["points"], [[10, 1.5], [20, 2.25]])
        self.assertEqual(empty["points"], [])


if __name__ == "__main__":
    unittest.main()
