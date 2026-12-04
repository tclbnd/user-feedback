import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestSocks5xBaseline(unittest.TestCase):
    def test_basic_session(self):
        proc = subprocess.run(
            [sys.executable, "-B", "socks5x_check.py", "fixtures/basic_socks5x.json"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertEqual(r0["final_state"], "ESTABLISHED")
        self.assertEqual(r0["steps"][1]["dst_addr"], "192.0.2.1")
        self.assertEqual(r0["steps"][1]["dst_port"], 443)

    def test_no_args_exit_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", "socks5x_check.py"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
