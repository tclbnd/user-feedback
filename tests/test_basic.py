import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(self.scratch.cleanup)
        self.binary = Path(os.environ.get("BTREELOG_BIN", "./btreelog")).resolve()

    def script(self, commands):
        run = subprocess.run([str(self.binary), "run", self.scratch.name], input=commands,
                             text=True, capture_output=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stderr)
        return [json.loads(line) for line in run.stdout.splitlines()]

    def test_write_and_reopen(self):
        self.script('PUT apple "on hold"\nPUT pear ""\nCHECKPOINT\n')
        rows = self.script("GET apple\nGET pear\nGET plum\n")
        self.assertEqual([r["value"] for r in rows], ["on hold", "", None])

    def test_transaction(self):
        rows = self.script("BEGIN\nPUT a first\nPUT a second\nGET a\nCOMMIT\nGET a\n")
        self.assertEqual([r["value"] for r in rows if r["op"] == "GET"], [None, "second"])
        self.script("BEGIN\nDEL a\nABORT\n")
        self.assertEqual(self.script("GET a\n")[0]["value"], "second")

    def test_simple_snapshot(self):
        rows = self.script("PUT a original\nSNAP\nPUT a replacement\nSGET 1 a\nGET a\nCLOSE 1\n")
        self.assertEqual([r["value"] for r in rows if "value" in r], ["original", "replacement"])

    def test_single_segment_scan(self):
        rows = self.script("PUT a 7\nPUT c 3\nPUT b 4\nSCAN a d\n")
        self.assertEqual(rows[-1]["rows"], [["a", "7"], ["b", "4"], ["c", "3"]])

    def test_compact_live_values(self):
        self.script("PUT x value\nCHECKPOINT\nPUT y other\nCOMPACT\n")
        self.assertEqual(self.script("SCAN\n")[0]["rows"], [["x", "value"], ["y", "other"]])


if __name__ == "__main__":
    unittest.main()
