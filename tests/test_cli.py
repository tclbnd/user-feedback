import json
import subprocess
import sys
import unittest


def run(*args):
    proc = subprocess.run([sys.executable, "-B", "swingcf_check.py", *args], capture_output=True, text=True)
    return proc.returncode, json.loads(proc.stdout)


class CliTest(unittest.TestCase):
    def test_basic_shape(self):
        code, report = run("fixtures/basic.json")
        self.assertEqual(code, 0)
        self.assertEqual((report["method"], report["n_users"], report["n_items"]), ("swing", 4, 4))
        self.assertEqual([n["item"] for n in report["neighbors"]], [0, 1])
        self.assertEqual(len(report["recommendations"]), 2)

    def test_missing_fixture(self):
        self.assertEqual(run("fixtures/missing.json"), (1, {"error": {"code": "BAD_FIXTURE"}}))


if __name__ == "__main__":
    unittest.main()
