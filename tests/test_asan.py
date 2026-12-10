import json
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / "tsgorilla_asan"


class SanitizedSmoke(unittest.TestCase):
    def test_query_and_two_buckets(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ops = root / "ops"
            ops.write_text("APPEND air 4 1\nAPPEND air 6 2\nAPPEND air 14 6\nFLUSH\n"
                           "QUERY air 4 20\nDOWNSAMPLE air 4 20 10\n")
            proc = subprocess.run([BIN, "script", root / "db", ops], capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        query, sample = map(json.loads, proc.stdout.splitlines())
        self.assertEqual(query["count"], 3)
        self.assertEqual([(b["bucket_start"], b["sum"]) for b in sample["buckets"]], [(4, 3), (14, 6)])


if __name__ == "__main__":
    unittest.main()
