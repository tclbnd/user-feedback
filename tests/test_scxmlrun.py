import json
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "scxmlrun_check.py"
BASIC = ROOT / "fixtures/basic_scxmlrun.json"


class BasicCliTests(unittest.TestCase):
    def call(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(ENTRY), *map(str, args)],
            cwd=ROOT, capture_output=True, text=True, timeout=5,
        )

    def test_sample(self):
        proc = self.call(BASIC)
        self.assertEqual(proc.returncode, 0)
        payload = json.loads(proc.stdout)
        self.assertIsNone(payload["error"])
        self.assertEqual(payload["steps"][0], {"event": None, "active": ["inbox"]})
        self.assertEqual(payload["steps"][-1], {"event": "close", "active": ["closed"]})
        self.assertEqual(payload["trace"][-1], "归档完成")

    def test_json_option(self):
        default = self.call(BASIC)
        explicit = self.call("--json", BASIC)
        self.assertEqual((explicit.returncode, explicit.stdout), (0, default.stdout))

    def test_usage(self):
        self.assertEqual(self.call().returncode, 2)
