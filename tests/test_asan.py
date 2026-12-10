import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "percolator_asan"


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
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "asan.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, check=True)
            self.assertNotIn("AddressSanitizer", r.stderr)
            self.assertNotIn("UndefinedBehaviorSanitizer", r.stderr)
            outs = [json.loads(x) for x in r.stdout.strip().splitlines()]
            self.assertTrue(outs[-1]["ok"] and outs[-1]["sum"] == 1000 and outs[-1]["roll_forwards"] >= 1)


if __name__ == "__main__":
    unittest.main()
