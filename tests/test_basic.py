import struct
import tempfile
import unittest
from pathlib import Path

from rankshift import compare, compare_file


class BasicComparison(unittest.TestCase):
    def test_two_separate_points(self):
        report = compare([-2, 2, 0, 3, 4, 1], shard_rows=1)
        self.assertEqual(report, dict(ok=True, n=2, positive=[1, 1], auc=0.0,
                                      cliff_delta=-1.0, median_diff=-5.0, rank_dev=None))

    def test_three_against_three_from_file(self):
        rows = [(0, 1, 0), (2, 1, 0), (10, 1, 0), (4, 1, 1), (6, 1, 1), (20, 1, 1)]
        payload = struct.pack("<8sQQ", b"RANK01\0\0", len(rows), 0)
        payload += b"".join(struct.pack("<ddq", *row) for row in rows)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "readings.bin"
            path.write_bytes(payload)
            report = compare_file(path, shard_rows=2)
        self.assertEqual(report["positive"], [3, 3])
        self.assertAlmostEqual(report["auc"], 2 / 9)
        self.assertAlmostEqual(report["cliff_delta"], -5 / 9)
        self.assertEqual(report["median_diff"], -4.0)
        self.assertAlmostEqual(report["rank_dev"], -0.7905694150420949)
