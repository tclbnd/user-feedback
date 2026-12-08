import json
import os
import resource
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = os.environ.get("WALPACK_BIN", str(ROOT / "walpack"))


class BenchTests(unittest.TestCase):
    def test_bench_throughput_and_memory(self):
        r = subprocess.run([BIN, "bench"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        self.assertTrue(d["ok"])
        self.assertGreaterEqual(d["total_bytes"], 32 * 1048576)
        self.assertGreaterEqual(d["mb_s"], 110.0, d)
        self.assertIn("peak_rss_bytes", d)
        self.assertLessEqual(d["peak_rss_bytes"], 12 * 1048576, d)


if __name__ == "__main__":
    unittest.main()
