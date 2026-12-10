import json
import subprocess
import unittest

from test_basic import CHAIN, ROOT, execute


class SanitizerTests(unittest.TestCase):
    def test_trace(self):
        run = execute("tricolorgc_asan", CHAIN + "COMPACT\nSNAPSHOT compact\n")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stderr, "")
        self.assertEqual(json.loads(run.stdout.splitlines()[-1])["span"], 0)

    def test_workload(self):
        run = subprocess.run([str(ROOT / "tricolorgc_asan"), "bench"],
                             text=True, capture_output=True, timeout=40)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stderr, "")
        data = json.loads(run.stdout)
        self.assertEqual((data["allocations"], data["writes"]), (300000, 1000000))


if __name__ == "__main__":
    unittest.main()
