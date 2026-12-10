import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / os.environ.get("BPTWAL_BIN", "bptwal")


def run_case(lines):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "case.txt"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True)
        return r


class TestEdge(unittest.TestCase):
    def test_invalid_inputs(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "db"
            bad_scripts = [
                ["OPEN %s 3" % db],                       # order < 4
                ["OPEN %s xyz" % db],                     # non-numeric order
                ["BOGUS"],                                # unknown command
                ["GET 1"],                                # command before OPEN
                ["OPEN %s 4" % db, "TX_BEGIN 1", "TX_BEGIN 1"],   # duplicate tx
                ["OPEN %s 4" % db, "TX_COMMIT 9"],        # commit unknown tx
                ["OPEN %s 4" % db, "TX_ABORT 9"],         # abort unknown tx
                ["OPEN %s 4" % db, "TX_PUT 1 1 1"],       # put with inactive tx
                ["OPEN %s 4" % db, "TX_DEL 2 1"],         # del with inactive tx
                ["OPEN %s 4" % db, "GET abc"],            # non-numeric key
                ["OPEN %s 4" % db, "RANGE 1 2 -3"],       # negative limit
                ["OPEN %s 4" % db, "GET"],                # arity
                ["OPEN %s 4" % db, "OPEN %s 4" % db],     # double open
                ["OPEN %s 4" % db, "TX_BEGIN 1", "TX_PUT 1 5 six"],  # non-numeric value
            ]
            for lines in bad_scripts:
                p = Path(td) / "bad.txt"
                p.write_text("\n".join(lines) + "\n", encoding="ascii")
                r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 1, msg=lines)
                self.assertEqual(r.stdout.strip().splitlines()[-1], '{"error":"INVALID"}', msg=lines)

    def test_cli_args(self):
        r = subprocess.run([str(BIN)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        r = subprocess.run([str(BIN), "run"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)

    def test_space_reclaim_and_reopen_persistence(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "db"
            lines = ["OPEN %s 8" % db, "TX_BEGIN 1"]
            for i in range(2000):
                lines.append("TX_PUT 1 %d %d" % (i, i))
            lines += ["TX_COMMIT 1", "CHECKPOINT"]
            lines += ["TX_BEGIN 2"]
            for i in range(1900):
                lines.append("TX_DEL 2 %d" % i)
            lines += ["TX_COMMIT 2", "CHECKPOINT", "CHECK"]
            r = run_case(lines)
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            outs = [json.loads(x) for x in r.stdout.strip().splitlines()]
            self.assertTrue(outs[-1]["valid"])
            self.assertEqual(outs[-1]["keys"], 100)
            snap = Path(db) / "tree.dat"
            wal = Path(db) / "wal.log"
            # 100 live keys -> small snapshot; WAL truncated at checkpoint.
            self.assertLessEqual(snap.stat().st_size, 40 + 100 * 16)
            self.assertLessEqual(wal.stat().st_size, 64)
            # Reopen in a fresh process: committed state survives, then delete
            # the rest and confirm the tree empties out cleanly.
            lines2 = ["OPEN %s 8" % db, "CHECK", "TX_BEGIN 3"]
            for i in range(1900, 2000):
                lines2.append("TX_DEL 3 %d" % i)
            lines2 += ["TX_COMMIT 3", "CHECKPOINT", "CHECK", "RANGE -10 3000 200"]
            r2 = run_case(lines2)
            self.assertEqual(r2.returncode, 0, msg=r2.stderr)
            outs2 = [json.loads(x) for x in r2.stdout.strip().splitlines()]
            self.assertTrue(outs2[1]["valid"])
            self.assertEqual(outs2[1]["keys"], 100)
            self.assertTrue(outs2[-2]["valid"])
            self.assertEqual(outs2[-2]["keys"], 0)
            self.assertEqual(outs2[-1]["items"], [])
            self.assertLessEqual((Path(db) / "tree.dat").stat().st_size, 40)


if __name__ == "__main__":
    unittest.main()
