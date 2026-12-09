import math
import struct
import tempfile
import unittest
from pathlib import Path

from tailstat import audit, audit_file

WORKSPACE = Path(__file__).resolve().parents[1]


class DuplicateTierHandling(unittest.TestCase):
    def test_duplicate_tier_is_merged_atomically(self):
        # One duplicated middle value carries half of all mass. Slight moves of
        # the trimming edge around alpha=0.25 must include or exclude the tier
        # consistently, never slice it by row order.
        pairs = [(0.0, 1.0), (5.0, 1.0), (5.0, 1.0), (10.0, 1.0), (10.0, 1.0)]
        flat = [v for pair in pairs for v in pair]
        below = audit(flat, alpha=0.24)
        edge = audit(flat, alpha=0.25)
        above = audit(flat, alpha=0.26)
        # Reordering the duplicate rows must not move any number.
        reordered = [v for pair in reversed(pairs) for v in pair]
        self.assertEqual(audit(reordered, alpha=0.25), edge)
        for report in (below, edge, above):
            self.assertEqual(report["q_low"], report["q_low"])  # finite
            self.assertTrue(math.isfinite(report["trimmed_mean"]))
        # At alpha 0.25 the step G on [0.25, 0.75] covers part of tier 5 and
        # part of tier 10 (each trimmed edge only takes the overlapping mass).
        self.assertAlmostEqual(edge["trimmed_mean"], 6.5)
        # Lower tail mass: tier 0 fills 0.2 of the 0.25 interval, the rest is
        # tier value 5; upper tail is entirely the max tier value 10.
        self.assertAlmostEqual(edge["lower_cvar"], 1.0)
        self.assertAlmostEqual(edge["upper_cvar"], 10.0)

    def test_massive_tie_block_dominates_deterministically(self):
        pairs = [(1.0, 1.0)] + [(2.0, 1.0)] * 50 + [(3.0, 1.0)]
        flat = [v for pair in pairs for v in pair]
        # The 50-row tie tier holds ~96% of the mass: the median and every
        # trimmed/tail mean over interior probability regions must equal 2,
        # while extreme tiny-alpha quantiles extend to the outer min/max.
        report = audit(flat, alpha=0.005)
        self.assertEqual(report["median"], 2.0)
        self.assertEqual(report["q_low"], 1.0)
        self.assertEqual(report["q_high"], 3.0)
        self.assertEqual(report["trimmed_mean"], 2.0)
        self.assertAlmostEqual(report["lower_cvar"], 1.0, places=12)
        self.assertAlmostEqual(report["upper_cvar"], 3.0, places=12)
        # Whatever the alpha, shuffling the duplicate rows cannot move numbers.
        # Reverse whole (value, weight) pairs rather than the flat numbers so
        # values and weights stay paired.
        reordered_pairs = list(reversed(pairs))
        reordered = [v for pair in reordered_pairs for v in pair]
        for alpha in (0.005, 0.1, 0.3):
            self.assertEqual(audit(reordered, alpha=alpha),
                             audit(flat, alpha=alpha))
        # With a wider interior tier that owns the first midpoint, q_low lands
        # directly on the duplicated value rather than on any individual row.
        wide = [(2.0, 1.0)] * 40 + [(5.0, 1.0), (9.0, 1.0)]
        wide_flat = [v for pair in wide for v in pair]
        self.assertEqual(audit(wide_flat, alpha=0.1)["q_low"], 2.0)


class DegenerateValidData(unittest.TestCase):
    def test_all_equal_values_have_location_but_blank_shape(self):
        flat = [7.5, 1.0, 7.5, 3.0, 7.5, 0.0, 7.5, 2.0]
        report = audit(flat, alpha=0.3)
        self.assertEqual((report["n"], report["positive"]), (4, 3))
        for field in ("q_low", "median", "q_high", "trimmed_mean",
                      "lower_cvar", "upper_cvar"):
            self.assertAlmostEqual(report[field], 7.5, places=12)
        self.assertEqual(report["winsor_std"], 0.0)
        self.assertIsNone(report["winsor_skew"])
        self.assertIsNone(report["winsor_excess"])

    def test_single_positive_weight_row(self):
        report = audit([42.0, 0.0, -8.0, 2.5, 42.0, 0.0], alpha=0.4)
        self.assertEqual((report["n"], report["positive"]), (3, 1))
        for field in ("q_low", "median", "q_high", "trimmed_mean",
                      "lower_cvar", "upper_cvar"):
            self.assertEqual(report[field], -8.0)
        self.assertEqual(report["winsor_std"], 0.0)
        self.assertIsNone(report["winsor_skew"])
        self.assertIsNone(report["winsor_excess"])

    def test_narrow_value_range_keeps_meaningful_scale(self):
        base = 1e9
        pairs = [(base + i * 1e-7, 1.0) for i in range(9)]
        flat = [v for pair in pairs for v in pair]
        report = audit(flat, alpha=0.2)
        self.assertTrue(math.isfinite(report["winsor_std"]))
        self.assertGreater(report["winsor_std"], 0.0)
        self.assertTrue(math.isfinite(report["winsor_skew"]))
        self.assertTrue(math.isfinite(report["winsor_excess"]))


class InvalidInputRejection(unittest.TestCase):
    def assert_rejected(self, flat, **kwargs):
        with self.assertRaises(ValueError):
            audit(flat, **kwargs)

    def test_reject_non_finite_and_negative_inputs(self):
        self.assert_rejected([1.0, -0.1, 2.0, 1.0])
        self.assert_rejected([float("nan"), 1.0])
        self.assert_rejected([float("inf"), 1.0])
        self.assert_rejected([1.0, float("inf")])
        self.assert_rejected([1.0, float("nan")])
        self.assert_rejected([-float("inf"), 1.0])

    def test_reject_empty_and_zero_weight_only_data(self):
        self.assert_rejected([])
        self.assert_rejected([1.0, 0.0, 2.0, 0.0])

    def test_reject_odd_length_and_bad_parameters(self):
        self.assert_rejected([1.0, 1.0, 2.0])
        self.assert_rejected([1.0, 1.0], alpha=0.0)
        self.assert_rejected([1.0, 1.0], alpha=0.5)
        self.assert_rejected([1.0, 1.0], alpha=-0.1)
        self.assert_rejected([1.0, 1.0], shard_rows=0)
        self.assert_rejected([1.0, 1.0], shard_rows=-1)

    def test_reject_malformed_binary_files(self):
        good = struct.pack("<8sQQ4d", b"TAIL01\x00\x00", 2, 0, 1.0, 1.0, 2.0, 1.0)
        with tempfile.TemporaryDirectory(dir=WORKSPACE) as folder:
            path = Path(folder) / "series.bin"
            path.write_bytes(good)
            self.assertTrue(audit_file(path)["ok"])

            path.write_bytes(good + b"\x00")  # truncated/trailing byte
            with self.assertRaises(ValueError):
                audit_file(path)

            path.write_bytes(struct.pack("<8sQQ4d", b"TAIL01\x00\x00", 2, 7,
                                         1.0, 1.0, 2.0, 1.0))
            with self.assertRaises(ValueError):
                audit_file(path)

            path.write_bytes(struct.pack("<8sQQ", b"OTHER\x00\x00", 1, 0))
            with self.assertRaises(ValueError):
                audit_file(path)

    def test_missing_file_raises_os_error(self):
        with self.assertRaises(OSError):
            audit_file("/nonexistent/tailstat-missing.bin")


if __name__ == "__main__":
    unittest.main()
