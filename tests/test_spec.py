import math
import unittest
from pathlib import Path

from energystat import audit, audit_file

ROOT = Path(__file__).resolve().parents[1]


def flat(rows):
    return [value for row in rows for value in row]


def close(actual, expected, rel=1e-10):
    if actual is None or expected is None:
        return actual is expected
    return math.isclose(actual, expected, rel_tol=rel, abs_tol=1e-12)


class SpecificationTests(unittest.TestCase):
    def test_sample_files_match_defined_formulas(self):
        grouped = audit_file(ROOT / "examples" / "readings.bin", shard_rows=3)
        self.assertEqual((grouped["n"], grouped["positive"], grouped["mode"]), (4, 4, "grouped"))
        self.assertAlmostEqual(grouped["energy"], 2.2222222222222223, places=12)
        self.assertAlmostEqual(grouped["normalized_energy"], 0.7407407407407409, places=12)
        self.assertAlmostEqual(grouped["cvm"], 0.08333333333333333, places=12)

        paired = audit_file(ROOT / "examples" / "pairs.bin", shard_rows=2)
        self.assertEqual((paired["n"], paired["positive"], paired["mode"]), (5, 5, "paired"))
        self.assertAlmostEqual(paired["distance_correlation"], 0.9030186925569453, places=12)
        self.assertAlmostEqual(paired["brownian_covariance_normalized"], 0.815442759107255, places=12)

    def test_grouped_scale_translation_and_weight_unit(self):
        rows = [(0.0, 1.0, 0.0), (1.0, 2.0, 0.0),
                (2.0, 1.0, 1.0), (5.0, 3.0, 1.0)]
        base = audit(flat(rows), mode="grouped", shard_rows=1)

        for scale, shift in ((2.0, 100.0), (-3.0, -7.0), (0.25, 1.0e6)):
            transformed = [(v * scale + shift, w * 13.0, g) for v, w, g in rows]
            got = audit(flat(transformed), mode="grouped", shard_rows=1)
            self.assertTrue(close(got["energy"], base["energy"] * abs(scale), 1e-9))
            self.assertTrue(close(got["normalized_energy"], base["normalized_energy"], 1e-10))
            self.assertTrue(close(got["cvm"], base["cvm"], 1e-10))

        rescaled_weights = [(v, w * 0.001, g) for v, w, g in rows]
        got = audit(flat(rescaled_weights), mode="grouped")
        for key in ("energy", "normalized_energy", "cvm"):
            self.assertTrue(close(got[key], base[key], 1e-12), key)

    def test_grouped_order_duplicate_atoms_and_zero_weights(self):
        rows = [(1.0, 1.0, 0.0), (2.0, 2.0, 0.0), (1.0, 2.0, 0.0),
                (3.0, 1.0, 1.0), (2.0, 3.0, 1.0), (99.0, 0.0, 1.0)]
        base = audit(flat(rows), mode="grouped", shard_rows=1)

        reordered = list(reversed(rows))
        got = audit(flat(reordered), mode="grouped", shard_rows=17)
        self.assertEqual(got["positive"], base["positive"])
        for key in ("energy", "normalized_energy", "cvm"):
            self.assertTrue(close(got[key], base[key], 1e-12), key)

        merged_atoms = [(1.0, 3.0, 0.0), (2.0, 2.0, 0.0),
                        (3.0, 1.0, 1.0), (2.0, 3.0, 1.0), (99.0, 0.0, 1.0)]
        merged = audit(flat(merged_atoms), mode="grouped")
        for key in ("energy", "normalized_energy", "cvm"):
            self.assertTrue(close(merged[key], base[key], 1e-12), key)

    def test_grouped_undefined_conventions(self):
        result = audit([3.0, 2.0, 0.0, 3.0, 1.0, 1.0], mode="grouped")
        self.assertEqual(result["energy"], 0.0)
        self.assertIsNone(result["normalized_energy"])
        self.assertIsNone(result["cvm"])

    def test_paired_transform_exchange_order_and_weights(self):
        rows = [(0.0, 0.0, 1.0), (1.0, 2.0, 1.0), (2.0, 1.0, 2.0),
                (3.0, 5.0, 1.0), (4.0, 4.0, 3.0)]
        base = audit(flat(rows), mode="paired")

        transformed = [(x * 2.5 + 100.0, y * -4.0 - 30.0, w * 11.0)
                       for x, y, w in rows]
        got = audit(flat(transformed), mode="paired", shard_rows=2)
        for key in ("distance_correlation", "brownian_covariance_normalized"):
            self.assertTrue(close(got[key], base[key], 1e-10), key)

        exchanged = [(y, x, w) for x, y, w in rows]
        got = audit(flat(exchanged), mode="paired")
        for key in ("distance_correlation", "brownian_covariance_normalized"):
            self.assertTrue(close(got[key], base[key], 1e-12), key)

        reordered = list(reversed(rows))
        got = audit(flat(reordered), mode="paired", shard_rows=3)
        for key in ("distance_correlation", "brownian_covariance_normalized"):
            self.assertTrue(close(got[key], base[key], 1e-12), key)

    def test_paired_undefined_conventions(self):
        one_positive = audit([1.0, 2.0, 3.0, 4.0, 5.0, 0.0], mode="paired")
        self.assertIsNone(one_positive["distance_correlation"])
        self.assertIsNone(one_positive["brownian_covariance_normalized"])

        constant_x = audit([1.0, 2.0, 1.0, 1.0, 4.0, 1.0], mode="paired")
        self.assertIsNone(constant_x["distance_correlation"])
        self.assertIsNone(constant_x["brownian_covariance_normalized"])

        constant_y = audit([1.0, 2.0, 1.0, 3.0, 2.0, 1.0], mode="paired")
        self.assertIsNone(constant_y["distance_correlation"])
        self.assertIsNone(constant_y["brownian_covariance_normalized"])

    def test_invalid_inputs_are_rejected(self):
        invalid_grouped = [
            [1.0, -1.0, 0.0, 2.0, 1.0, 1.0],
            [1.0, 0.0, 0.0, 2.0, 0.0, 1.0],
            [float("nan"), 1.0, 0.0, 2.0, 1.0, 1.0],
            [1.0, 1.0, 2.0, 2.0, 1.0, 1.0],
            [1.0, 1.0, 0.0],
        ]
        for rows in invalid_grouped:
            with self.assertRaises(ValueError):
                audit(rows, mode="grouped")

        invalid_paired = [
            [1.0, 2.0, -1.0, 3.0, 4.0, 1.0],
            [1.0, 2.0, 0.0, 3.0, 4.0, 0.0],
            [float("inf"), 2.0, 1.0, 3.0, 4.0, 1.0],
        ]
        for rows in invalid_paired:
            with self.assertRaises(ValueError):
                audit(rows, mode="paired")

        with self.assertRaises(ValueError):
            audit([1.0, 2.0, 3.0], mode="invalid")
        with self.assertRaises(ValueError):
            audit([1.0, 2.0, 3.0], shard_rows=0)

    def test_missing_file_is_reported(self):
        with self.assertRaises((OSError, ValueError)):
            audit_file(ROOT / "examples" / "missing.bin")
