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

    def run_db(self, db, commands):
        run = subprocess.run([str(self.binary), "run", str(db)], input=commands,
                             text=True, capture_output=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stderr)
        return [json.loads(line) for line in run.stdout.splitlines()]

    def interrupt(self, db, point):
        run = subprocess.run([str(self.binary), "interrupt", str(db), point],
                             text=True, capture_output=True, timeout=20)
        self.assertEqual(run.returncode, 86, run.stderr)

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

    def test_scan_boundary_and_byte_order(self):
        rows = self.script(
            'PUT z 1\nPUT a 2\nPUT m 3\nPUT aa 4\n'
            'SCAN a z\nSCAN a aa\nSCAN \n'
        )
        scans = [row["rows"] for row in rows if row["op"] == "SCAN"]
        self.assertEqual(scans[0], [["a", "2"], ["aa", "4"], ["m", "3"]])
        self.assertEqual(scans[1], [["a", "2"]])
        self.assertEqual(scans[2], [["a", "2"], ["aa", "4"], ["m", "3"], ["z", "1"]])

    def test_snapshot_stable_across_compaction_and_deletes(self):
        rows = self.script(
            'PUT item-1 old\nPUT item-2 keep\nSNAP\n'
            'PUT item-1 new\nDEL item-2\nCOMPACT\n'
            'SGET 1 item-1\nSGET 1 item-2\nGET item-1\nGET item-2\nSCAN\n'
        )
        values = {(row["op"], row["key"]): row["value"]
                  for row in rows if row["op"] in ("GET", "SGET")}
        self.assertEqual(values[("SGET", "item-1")], "old")
        self.assertEqual(values[("SGET", "item-2")], "keep")
        self.assertEqual(values[("GET", "item-1")], "new")
        self.assertIsNone(values[("GET", "item-2")])
        self.assertEqual([row["rows"] for row in rows if row["op"] == "SCAN"][-1],
                         [["item-1", "new"]])

        reopened = self.script("GET item-1\nGET item-2\nSCAN\n")
        self.assertEqual([row["value"] for row in reopened[:2]], ["new", None])
        self.assertEqual(reopened[-1]["rows"], [["item-1", "new"]])

    def test_torn_and_bad_checksum_wal_tail_is_discarded(self):
        for corruption in ("partial", "bad-crc"):
            db = Path(self.scratch.name) / corruption
            self.run_db(db, "PUT confirmed-1 one\nPUT confirmed-2 two\n")
            wal = next(db.glob("wal-*.log"))
            valid_prefix = wal.read_bytes()
            with wal.open("ab") as handle:
                if corruption == "partial":
                    handle.write(b"BTL1")
                else:
                    handle.write(b"BTL1" + (0).to_bytes(4, "little") +
                                 (3).to_bytes(8, "little") + (0).to_bytes(4, "little") +
                                 b"DONE" + (0).to_bytes(4, "little"))

            rows = self.run_db(db, "GET confirmed-1\nGET confirmed-2\n")
            self.assertEqual([row["value"] for row in rows], ["one", "two"])
            self.run_db(db, "PUT confirmed-3 three\n")
            rows = self.run_db(db, "GET confirmed-1\nGET confirmed-2\nGET confirmed-3\n")
            self.assertEqual([row["value"] for row in rows], ["one", "two", "three"])
            self.assertEqual(wal.stat().st_size, len(valid_prefix))

    def test_interrupt_at_compaction_boundaries_recovers(self):
        for point in ("staged", "published"):
            db = Path(self.scratch.name) / point
            self.run_db(db, "PUT slot-a initial\nPUT slot-b initial\n")
            self.interrupt(db, point)
            rows = self.run_db(db, "GET slot-a\nGET slot-b\nSCAN\n")
            self.assertEqual([row["value"] for row in rows[:2]], ["initial", "initial"])
            self.assertEqual(rows[-1]["rows"], [["slot-a", "initial"], ["slot-b", "initial"]])

            self.run_db(db, "PUT slot-a next\nDEL slot-b\nPUT slot-c new\n")
            rows = self.run_db(db, "SCAN\nGET slot-a\nGET slot-b\nGET slot-c\n")
            scan = next(row["rows"] for row in rows if row["op"] == "SCAN")
            self.assertEqual(scan, [["slot-a", "next"], ["slot-c", "new"]])
            values = {(row["op"], row["key"]): row["value"]
                      for row in rows if row["op"] == "GET"}
            self.assertEqual(values[("GET", "slot-a")], "next")
            self.assertIsNone(values[("GET", "slot-b")])
            self.assertEqual(values[("GET", "slot-c")], "new")


if __name__ == "__main__":
    unittest.main()
