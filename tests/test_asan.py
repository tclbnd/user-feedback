import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = """CLUSTER 3 8 2
ELECT 0
STEP 6
SET 0 1 31 9223372036854775807
ADD 0 2 31 1
STEP 8
CRASH 1
RESTART 1
READ 0 31 wrapped
STEP 6
STATE 1
"""


class SanitizerTest(unittest.TestCase):
    def test_signed_boundary_and_restart(self):
        env = dict(os.environ, ASAN_OPTIONS="halt_on_error=1", UBSAN_OPTIONS="halt_on_error=1")
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            path = Path(folder) / "scenario.txt"
            path.write_text(SCENARIO, encoding="ascii")
            result = subprocess.run(
                [str(ROOT / "paxoslog_asan"), "run", str(path)], cwd=ROOT,
                text=True, capture_output=True, env=env, timeout=15,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(rows[-2]["value"], -(1 << 63))
        self.assertEqual((rows[-1]["base"], rows[-1]["values"][31]), (2, -(1 << 63)))
