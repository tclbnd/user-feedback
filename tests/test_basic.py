import math
from pathlib import Path
import struct
import tempfile
import unittest

from betastat import audit, audit_file


def flat(rows):
    return [value for row in rows for value in row]


class BasicBeta(unittest.TestCase):
    def test_identical_returns(self):
        result = audit([1, 1, 1, 2, 2, 2, 4, 4, 1], shard_rows=2)
        self.assertEqual((result["ok"], result["n"], result["positive"]), (True, 3, 3))
        self.assertEqual(result["beta"], 1.0)
        self.assertEqual(result["alpha"], 0.0)
        self.assertEqual(result["tracking_error"], 0.0)
        self.assertIsNone(result["info_ratio"])
        self.assertEqual(result["downside_beta"], 1.0)

    def test_sample_file(self):
        sample = Path(__file__).resolve().parents[1] / "examples" / "sample.bin"
        result = audit_file(sample)
        self.assertAlmostEqual(result["beta"], 1.0)
        self.assertAlmostEqual(result["alpha"], 1.0)
        self.assertEqual(result["tracking_error"], 0.0)
        self.assertIsNone(result["info_ratio"])

    def test_baseline_shift_is_invariant(self):
        # Integral returns are exactly representable at the shifted scale, so
        # the shift introduces no encoding rounding.  Beta, tracking error,
        # information ratio and downside beta are translation invariant;
        # alpha moves by (1 - beta) times the shift, as the definition of
        # alpha = mean_p - beta * mean_b implies.
        base = [((i % 21) - 10, (i * 3) % 17 - 8, 1 + i % 5) for i in range(120)]
        ref = audit(flat(base))
        for offset in (1e6, 1e9, 1e12):
            shifted = audit(flat([(b + offset, p + offset, w)
                                  for b, p, w in base]))
            for key in ("beta", "tracking_error", "info_ratio", "downside_beta"):
                self.assertAlmostEqual(shifted[key], ref[key], places=12)
            self.assertAlmostEqual(
                shifted["alpha"] - ref["alpha"],
                (1.0 - ref["beta"]) * offset,
                delta=abs(offset) * 1e-12,
            )

    def test_fixed_excess_shifts_alpha(self):
        base = [(i / 10 - 3, i / 10 - 2.7, 2) for i in range(60)]
        ref = audit(flat(base))
        bumped = audit(flat([(b, p + 0.5, w) for b, p, w in base]))
        self.assertAlmostEqual(bumped["alpha"] - ref["alpha"], 0.5, places=12)
        self.assertAlmostEqual(bumped["beta"], ref["beta"], places=12)
        self.assertAlmostEqual(bumped["tracking_error"], ref["tracking_error"], places=12)

    def test_synchronised_scaling(self):
        base = [(i / 7 - 4, i / 5 - 2, 1 + i % 4) for i in range(80)]
        ref = audit(flat(base))
        for factor in (1e-9, 1e9):
            scaled = audit(flat([(b * factor, p * factor, w) for b, p, w in base]))
            self.assertAlmostEqual(scaled["beta"], ref["beta"], places=12)
            self.assertAlmostEqual(scaled["tracking_error"] / factor, ref["tracking_error"], places=12)
            self.assertAlmostEqual(scaled["info_ratio"], ref["info_ratio"], places=12)

    def test_extreme_weight_units(self):
        # Every statistic is a ratio of weight sums, so a common positive
        # weight factor must leave them unchanged up to the final rounding
        # of the scaled weights themselves.
        base = [(i / 3 - 5, i / 4 - 1, 1 + i % 6) for i in range(70)]
        ref = audit(flat(base))
        for factor in (1e-300, 1e300):
            scaled = audit(flat([(b, p, w * factor) for b, p, w in base]))
            for key in ("beta", "tracking_error", "info_ratio", "downside_beta"):
                self.assertAlmostEqual(scaled[key], ref[key], places=12)

    def test_wide_signed_span(self):
        rows = [(-1e150, -1e150, 3), (1e150, 1e150, 2), (0.0, 0.0, 1)]
        result = audit(flat(rows))
        self.assertAlmostEqual(result["beta"], 1.0, places=12)
        self.assertEqual(result["tracking_error"], 0.0)
        self.assertIsNone(result["info_ratio"])

    def test_tiny_paired_difference_survives(self):
        baseline = 1e8
        rows = [(baseline + i, baseline + i + (1e-6 if i % 2 else -1e-6), 1)
                for i in range(40)]
        result = audit(flat(rows))
        self.assertGreater(result["tracking_error"], 0.0)
        self.assertIsNotNone(result["info_ratio"])

    def test_degenerate_tracking_error(self):
        result = audit([0, 0, 1, 0, 0, 2, 0, 0, 3])
        self.assertEqual(result["tracking_error"], 0.0)
        self.assertIsNone(result["info_ratio"])


    def test_zero_weight_outliers_are_validated_but_ignored(self):
        rows = [(0, 0, 0), (1, 3, 2), (5, 9, 0), (2, 2, 1)]
        result = audit(flat(rows))
        self.assertEqual((result["n"], result["positive"]), (4, 2))
        with self.assertRaises(ValueError):
            audit([1, 1, 0, 2, 2, 0, 3, float("nan"), 0])

    def test_shard_and_order_invariance(self):
        rows = [((i % 11) / 8 - 0.6, (i % 7) / 5 - 0.3, 1 + i % 4)
                for i in range(150)]
        reference = audit(flat(rows))
        for order in (rows, rows[::-1], rows[40:] + rows[:40]):
            for shard in (1, 3, 16, 4096):
                got = audit(flat(order), shard_rows=shard)
                for key in ("beta", "alpha", "tracking_error", "info_ratio", "downside_beta"):
                    self.assertEqual(got[key], reference[key])

    def test_split_weights_are_equivalent(self):
        rows = [((i % 9) / 4 - 1, (i % 5) / 2 - 0.5, 2 + i % 3) for i in range(60)]
        split = []
        for row in rows:
            b, p, w = row
            split.extend([(b, p, w / 2), (b, p, w / 2)])
        a = audit(flat(rows))
        b2 = audit(flat(split))
        for key in ("beta", "alpha", "tracking_error", "info_ratio", "downside_beta"):
            self.assertEqual(b2[key], a[key])


    def test_layout_equivalence_and_file_errors(self):
        header = struct.Struct("<8sQQ")
        float_row = struct.Struct("<ddd")
        count_row = struct.Struct("<ddQ")
        rows = [(1.0, 2.0, 4.0), (3.0, 5.0, 2.0), (2.0, 1.0, 1.0)]
        here = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory(dir=here) as folder:
            path = Path(folder) / "rows.bin"
            payload = header.pack(b"BETA01\0\0", len(rows), 0)
            payload += b"".join(float_row.pack(*r) for r in rows)
            path.write_bytes(payload)
            reference = audit_file(path)
            payload = header.pack(b"BETA01\0\0", len(rows), 1)
            payload += b"".join(count_row.pack(*r) for r in
                                 [(1.0, 2.0, 4), (3.0, 5.0, 2), (2.0, 1.0, 1)])
            path.write_bytes(payload)
            self.assertEqual(audit_file(path), reference)
            path.write_bytes(payload[:-24])
            with self.assertRaises(ValueError):
                audit_file(path)
            path.write_bytes(b"BETA01\0\0")
            with self.assertRaises(ValueError):
                audit_file(path)
        with self.assertRaises(OSError):
            audit_file(here / "no-such-file.bin")

    def test_invalid_inputs_rejected(self):
        for rows in ([], [1, 1], [1, 1, True], [1, 1, "1"], [1, 1, -2],
                     [1, 1, float("nan")], [float("inf"), 1, 1]):
            with self.assertRaises(ValueError):
                audit(rows)
        with self.assertRaises(ValueError):
            audit([1, 1, 1], shard_rows=0)
        with self.assertRaises(ValueError):
            audit([1, 1, 1], shard_rows=2.5)


if __name__ == "__main__":
    unittest.main()
