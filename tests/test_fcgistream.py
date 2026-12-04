import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestFcgistreamBaseline(unittest.TestCase):
    def test_basic_request(self):
        proc = subprocess.run(
            [sys.executable, "-B", "fcgistream_check.py", "fixtures/basic_fcgistream.json"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["requests"][0]["role"], "RESPONDER")
        self.assertEqual(r0["requests"][0]["params"]["REQUEST_METHOD"], "GET")

    def test_no_args_exit_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", "fcgistream_check.py"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
