import json
from pathlib import Path
import subprocess
import tempfile
import unittest


class Sanitized(unittest.TestCase):
    def test_single_key_lifecycle(self):
        binary = Path(__file__).resolve().parents[1] / "cowbtree_asan"
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            ops = work / "script"
            ops.write_text("BEGIN 1\nPUT 1 x quoted\"value\nCOMMIT 1\n"
                           "GET 0 x\nBEGIN 2\nDEL 2 x\nCOMMIT 2\n"
                           "GET 0 x\nDUMP\n")
            run = subprocess.run([binary, "script", work / "db", ops],
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(run.stderr, "")
            lines = [json.loads(line) for line in run.stdout.splitlines()]
            self.assertEqual(lines[1]["val"], 'quoted"value')
            self.assertEqual(lines[3]["found"], False)
            self.assertEqual(lines[4]["count"], 0)


if __name__ == "__main__":
    unittest.main()
