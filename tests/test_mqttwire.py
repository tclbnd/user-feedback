import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestMqttwireBaseline(unittest.TestCase):
    def test_basic_fixture(self):
        proc = subprocess.run(
            [sys.executable, "-B", "mqttwire_check.py", "fixtures/basic_mqttwire.json"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)[0]
        self.assertTrue(data["valid"])
        r0, r1 = data["results"]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["packet_type"], "PUBLISH")
        self.assertEqual(r0["topic"], "a/b")
        self.assertEqual(r0["payload_len"], 2)
        self.assertEqual(r1["matched"], ["sensors/+/room1", "sensors/#"])

    def test_no_args_exit_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", "mqttwire_check.py"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
