import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

BINARY = Path(os.environ.get("SEGLOG_BIN", "./seglog")).resolve()


class Cli(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def execute(self, script, code=0):
        source = self.root / "ops"
        source.write_text(script, encoding="utf-8")
        p = subprocess.run([BINARY, "run", self.root / "db", source], capture_output=True, text=True, timeout=10)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        self.assertEqual(p.stderr, "")
        return [json.loads(line) for line in p.stdout.splitlines()]

    def test_put_delete_and_empty_value(self):
        rows = self.execute('PUT "two words" ""\nGET "two words"\nDEL "two words"\nGET "two words"\n')
        self.assertTrue(rows[1]["found"])
        self.assertEqual(rows[1]["value"], "")
        self.assertFalse(rows[3]["found"])

    def test_snapshot(self):
        rows = self.execute("PUT k old\nSNAP_OPEN\nPUT k new\nSNAP_GET 1 k\nSNAP_CLOSE 1\nSNAP_GET 1 k\n")
        self.assertEqual(rows[3]["value"], "old")
        self.assertEqual(rows[5]["status"], "ERR_SNAP")

    def test_batch(self):
        rows = self.execute("PUT a old\nBATCH\nDEL a\nPUT b second\nPUT b final\nCOMMIT\nGET a\nGET b\n")
        self.assertEqual(rows[1]["op"], "COMMIT")
        self.assertFalse(rows[2]["found"])
        self.assertEqual(rows[3]["value"], "final")

    def test_compact_and_reopen(self):
        rows = self.execute("PUT a old\nROTATE\nPUT a new\nCOMPACT\nREOPEN\nGET a\nSTATS\n")
        self.assertEqual(rows[-2]["value"], "new")
        self.assertGreaterEqual(rows[-1]["segments"], 1)
        self.assertTrue((self.root / "db" / "MANIFEST").is_file())

    def test_input_validation(self):
        rows = self.execute('PUT missing\n', code=1)
        self.assertEqual(rows, [{"op": "ERROR", "status": "ERR_SCRIPT"}])
        rows = self.execute("PUT wide " + "v" * 1025 + "\n" + "SNAP_OPEN\n" * 6)
        self.assertIn(rows[0]["status"], ("OK", "ERR_VAL_LIMIT"))
        self.assertEqual([row["status"] for row in rows[1:5]], ["OK"] * 4)
        for row in rows[5:]:
            self.assertIn(row["status"], ("OK", "ERR_SNAP_LIMIT"))


if __name__ == "__main__":
    unittest.main()
