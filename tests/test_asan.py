import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "percolator_asan"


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


def run_lines(lines):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "asan.txt"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run(
            [str(BIN), "run", str(p)],
            capture_output=True, text=True, check=True,
        )
        self_check = (
            "AddressSanitizer" not in r.stderr
            and "UndefinedBehaviorSanitizer" not in r.stderr
            and "runtime error" not in r.stderr
        )
        return [json.loads(x) for x in r.stdout.strip().splitlines()], self_check


class TestAsan(unittest.TestCase):
    def test_roll_forward_and_roll_back_asan(self):
        lines = [
            "INIT 8 5",
            "PUT_INIT a0 500",
            "PUT_INIT a1 500",
            "BEGIN t1",
            "SET t1 a0 400",
            "SET t1 a1 600",
            "PREWRITE t1 a0",
            "COMMIT_PRIMARY t1",
            "CRASH_TX t1",
            "TICK 10",
            "AUDIT_SUM a 2",
        ]
        outs, clean = run_lines(lines)
        self.assertTrue(clean)
        self.assertTrue(
            outs[-1]["ok"] and outs[-1]["sum"] == 1000
            and outs[-1]["roll_forwards"] >= 1
        )

    def test_roll_back_path_asan(self):
        # Crashed before any primary decision: every lock rolls back and the
        # original balances are restored with no torn state.
        lines = [
            "INIT 8 5",
            "PUT_INIT b0 300",
            "PUT_INIT b1 700",
            "BEGIN tx",
            "SET tx b0 100",
            "SET tx b1 900",
            "PREWRITE tx b0",
            "CRASH_TX tx",
            "TICK 10",
            "READ_SNAP b0",
            "READ_SNAP b1",
            "AUDIT_SUM b 2",
        ]
        outs, clean = run_lines(lines)
        self.assertTrue(clean)
        snaps = [o for o in outs if o.get("op") == "read_snap"]
        self.assertEqual([o["value"] for o in snaps], [300, 700])
        self.assertTrue(
            outs[-1]["ok"] and outs[-1]["sum"] == 1000
            and outs[-1]["roll_backs"] >= 1
        )

    def test_mixed_forward_and_back_asan(self):
        # One roll-forward seed and one roll-back seed in a single run: both
        # counters must be exercised while the four-key total is conserved.
        lines = [
            "INIT 8 5",
            "PUT_INIT c0 400", "PUT_INIT c1 400",
            "PUT_INIT c2 400", "PUT_INIT c3 400",
            "BEGIN fwd",
            "SET fwd c0 300", "SET fwd c1 500",
            "PREWRITE fwd c0", "COMMIT_PRIMARY fwd",
            "CRASH_TX fwd",
            "TICK 10",
            "BEGIN back",
            "SET back c2 250", "SET back c3 550",
            "PREWRITE back c2",
            "CRASH_TX back",
            "TICK 10",
            "AUDIT_SUM c 4",
        ]
        outs, clean = run_lines(lines)
        self.assertTrue(clean)
        audit = outs[-1]
        self.assertTrue(audit["ok"])
        self.assertEqual(audit["sum"], 1600)
        self.assertGreaterEqual(audit["roll_forwards"], 1)
        self.assertGreaterEqual(audit["roll_backs"], 1)


if __name__ == "__main__":
    unittest.main()
