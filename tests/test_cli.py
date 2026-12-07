import json
import subprocess
import sys
import unittest


def run(*args):
    proc = subprocess.run([sys.executable, "-B", "ialsrec_check.py", *args], capture_output=True, text=True)
    return proc.returncode, json.loads(proc.stdout)


class CliTest(unittest.TestCase):
    def test_basic_shape(self):
        code, report = run("fixtures/basic.json")
        self.assertEqual(code, 0)
        self.assertEqual((report["n_users"], report["n_items"], report["factors"]), (3, 4, 2))
        self.assertEqual(len(report["loss"]), 3)
        self.assertEqual(len(report["recommendations"][0]["items"]), 2)

    def test_missing_fixture(self):
        self.assertEqual(run("fixtures/missing.json"), (1, {"error": {"code": "BAD_FIXTURE"}}))


if __name__ == "__main__":
    unittest.main()
