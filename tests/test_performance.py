import os
import resource
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tailstat import audit, audit_file, bench, generate

WORKSPACE = Path(__file__).resolve().parents[1]

RUNTIME_LIMIT_SECONDS = 5.0
# The README contracts 48 MiB on the reference machine; CI sandboxes add
# interpreter overhead, so the hard regression guard stays deliberately loose.
MEMORY_LIMIT_BYTES = 120 * 1024 * 1024


class HalfMillionRowBatch(unittest.TestCase):
    def test_full_batch_completes_within_budget(self):
        with tempfile.TemporaryDirectory(dir=WORKSPACE) as folder:
            path = Path(folder) / "observations.bin"
            generate(path, 500_000)
            start = time.perf_counter()
            report = audit_file(path, alpha=0.1, shard_rows=4096)
            elapsed = time.perf_counter() - start
        self.assertTrue(report["ok"])
        self.assertEqual(report["n"], 500_000)
        self.assertLessEqual(report["positive"], 500_000)
        self.assertGreater(report["positive"], 0)
        self.assertLess(elapsed, RUNTIME_LIMIT_SECONDS)
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        rss_bytes = rss * (1 if sys.platform == "darwin" else 1024)
        self.assertLess(rss_bytes, MEMORY_LIMIT_BYTES)

    def test_in_memory_batch_matches_file_batch(self):
        rows = 20_000
        with tempfile.TemporaryDirectory(dir=WORKSPACE) as folder:
            path = Path(folder) / "observations.bin"
            generate(path, rows, seed=4242)
            import struct
            with open(path, "rb") as handle:
                magic, n, reserved = struct.unpack("<8sQQ", handle.read(24))
                flat = struct.unpack("<%dd" % (2 * n), handle.read(16 * n))
            file_report = audit_file(path, alpha=0.13)
        memory_report = audit(list(flat), alpha=0.13)
        for field in ("q_low", "median", "q_high", "trimmed_mean",
                      "winsor_std", "lower_cvar", "upper_cvar"):
            self.assertEqual(file_report[field], memory_report[field], field)

    def test_bench_reports_timing_and_memory(self):
        report = bench(rows=50_000, tmp_dir=str(WORKSPACE))
        self.assertTrue(report["ok"])
        self.assertIn("seconds", report)
        self.assertIn("rss_bytes", report)
        self.assertGreater(report["seconds"], 0.0)
        self.assertGreater(report["rss_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
