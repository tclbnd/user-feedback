import json
import subprocess
import sys
import unittest


def run(*args):
    proc = subprocess.run([sys.executable, "-B", "saeprune_check.py", *args], capture_output=True, text=True)
    return proc.returncode, json.loads(proc.stdout)


class CliTest(unittest.TestCase):
    def test_basic_codes(self):
        code, report = run("fixtures/basic.json")
        self.assertEqual(code, 0)
        self.assertEqual([[c["feature"] for c in row] for row in report["codes"]], [[0], [1]])
        self.assertEqual(report["l0"], 1)

    def test_missing_fixture(self):
        self.assertEqual(run("fixtures/missing.json"), (1, {"error": {"code": "BAD_FIXTURE"}}))


if __name__ == "__main__":
    unittest.main()
