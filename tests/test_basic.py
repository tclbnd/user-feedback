import os
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = os.environ.get("LSEQDOC_BIN", str(ROOT / "lseqdoc"))


class BasicDocTest(unittest.TestCase):
    def test_single_replica_edit(self):
        r = subprocess.run(
            [BIN, "run", str(ROOT / "examples/basic.ops")],
            capture_output=True, text=True, check=True,
        )
        lines = [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
        self.assertIn("TEXT 0 7 heworld", lines)
        self.assertIn("STATE 0 visible=7 tombstones=3 pending=0 vv=13,0", lines)


if __name__ == "__main__":
    unittest.main()
