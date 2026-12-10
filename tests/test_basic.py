import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "percolator"


def _usable_tempdir():
    """Return a temp root where creating a directory, writing a file inside
    it, and removing everything all succeed.  Some sandboxes refuse file
    writes (EPERM) inside the default TMPDIR even though directory creation
    works, which breaks TemporaryDirectory; the workspace-local tmp dir is a
    reliable fallback.  Falls back to the system default when everything
    works normally, so this is a no-op outside restricted sandboxes."""
    system = Path(tempfile.gettempdir())
    workspace = ROOT / "tmp"
    for candidate in (system, workspace):
        probe_dir = None
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe_dir = tempfile.mkdtemp(prefix="probe_", dir=str(candidate))
            probe_file = Path(probe_dir) / "f"
            probe_file.write_bytes(b"payload")
            if probe_file.read_bytes() != b"payload":
                raise OSError("probe round-trip mismatch")
            probe_file.unlink()
            os.rmdir(probe_dir)
            probe_dir = None
            return str(candidate)
        except OSError:
            if probe_dir is not None:
                shutil.rmtree(probe_dir, ignore_errors=True)
            continue
    return None


tempfile.tempdir = _usable_tempdir()


def run_lines(lines, check=True):
    """Drive the engine with a script and return parsed JSON output lines."""
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "case.txt"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run(
            [str(BIN), "run", str(p)],
            capture_output=True, text=True, check=check,
        )
        return [json.loads(x) for x in r.stdout.strip().splitlines()], r


class TestBasic(unittest.TestCase):
    def test_simple_transfer(self):
        lines = [
            "INIT 4 10",
            "PUT_INIT a0 100",
            "PUT_INIT a1 100",
            "BEGIN t1",
            "SET t1 a0 70",
            "SET t1 a1 130",
            "COMMIT t1 a0",
            "AUDIT_SUM a 2",
        ]
        outs, _ = run_lines(lines)
        self.assertTrue(outs[-2]["ok"])
        self.assertEqual(outs[-1]["sum"], 200)

    def test_live_lock_blocks_then_snapshot_isolation(self):
        # t1 holds a live lock; t2 must observe LOCKED, never a torn value,
        # and after commit the new values become visible atomically.
        lines = [
            "INIT 4 10",
            "PUT_INIT a0 100", "PUT_INIT a1 100",
            "BEGIN t1",
            "SET t1 a0 70", "SET t1 a1 130",
            "PREWRITE t1 a0",
            "BEGIN t2",
            "GET t2 a0",                 # live lock -> LOCKED
            "SET t2 a0 99",
            "PREWRITE t2 a0",            # cannot prewrite a locked key
            "COMMIT_PRIMARY t1",
            "COMMIT_SECONDARY t1 a1",
            "READ_SNAP a0",
            "READ_SNAP a1",
            "AUDIT_SUM a 2",
        ]
        outs, _ = run_lines(lines)
        get_t2 = next(o for o in outs if o.get("op") == "get"
                      and o.get("tx") == "t2")
        self.assertFalse(get_t2["ok"])
        self.assertEqual(get_t2["error"], "LOCKED")
        pre_t2 = next(o for o in outs if o.get("op") == "prewrite"
                      and o.get("tx") == "t2")
        self.assertFalse(pre_t2["ok"])
        snaps = [o for o in outs if o.get("op") == "read_snap"]
        self.assertEqual([o["value"] for o in snaps], [70, 130])
        self.assertEqual(outs[-1]["sum"], 200)

    def test_roll_back_orphan_after_crash(self):
        # Client crashes after prewrite (no primary decision): expired locks
        # must be rolled back by the next reader and the balance restored.
        lines = [
            "INIT 4 5",
            "PUT_INIT a0 500", "PUT_INIT a1 500",
            "BEGIN rb",
            "SET rb a0 400", "SET rb a1 600",
            "PREWRITE rb a0",
            "CRASH_TX rb",
            "TICK 10",
            "READ_SNAP a0",
            "READ_SNAP a1",
            "AUDIT_SUM a 2",
        ]
        outs, _ = run_lines(lines)
        snaps = [o for o in outs if o.get("op") == "read_snap"]
        self.assertEqual([o["value"] for o in snaps], [500, 500])
        audit = outs[-1]
        self.assertTrue(audit["ok"])
        self.assertEqual(audit["sum"], 1000)
        self.assertGreaterEqual(audit["roll_backs"], 1)

    def test_write_write_conflict_rejected(self):
        # t2 commits a new version of a0.  t3 started from an older snapshot
        # and then tries to prewrite a0: the write-write conflict check must
        # reject it so t2's committed update is never overwritten.
        lines = [
            "INIT 4 10",
            "PUT_INIT a0 100",
            "BEGIN t3",                          # old snapshot, buffered first
            "GET t3 a0",
            "SET t3 a0 30",
            "BEGIN t2",
            "SET t2 a0 20",
            "COMMIT t2 a0",                      # t2 commits first
            "PREWRITE t3 a0",                    # stale t3 must conflict
            "READ_SNAP a0",
        ]
        outs, _ = run_lines(lines)
        pre_t3 = next(o for o in outs if o.get("op") == "prewrite"
                      and o.get("tx") == "t3")
        self.assertFalse(pre_t3["ok"])
        self.assertEqual(pre_t3["error"], "CONFLICT")
        self.assertEqual(outs[-1]["value"], 20)  # t2 wins, t3 never applied

    def test_invalid_instruction_exits_1(self):
        lines = ["INIT 2 5", "BOGUS x y"]
        _, r = run_lines(lines, check=False)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1]),
                         {"error": "INVALID"})

    def test_bad_cli_exits_2(self):
        r = subprocess.run([str(BIN)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
