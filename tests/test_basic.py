import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "pagewal"


class TestBasic(unittest.TestCase):
    def test_commit_and_clean_reopen(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            ops = d / "ops.txt"
            ops.write_text(
                "BEGIN 1\nPUT 1 alpha one\nPUT 1 beta two\nCOMMIT 1\n"
                "FLUSH\nCRASH_REOPEN\nGET 0 alpha\nGET 0 beta\nDUMP\n",
                encoding="utf-8",
            )
            r = subprocess.run([str(BIN), "script", str(d / "db"), str(ops)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            lines = [json.loads(l) for l in r.stdout.strip().splitlines()]
            self.assertEqual(lines[0]["val"], "one")
            self.assertEqual(lines[1]["val"], "two")
            self.assertEqual(lines[-1]["count"], 2)


if __name__ == "__main__":
    unittest.main()
