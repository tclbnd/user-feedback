import math
import struct
import tempfile
import unittest
from pathlib import Path

from lregstat import audit, audit_file, generate


class Regression(unittest.TestCase):
    def test_linear(self):
        out = audit([-1, 1, 1, 0, 3, 1, 1, 5, 1], 1, 0.25, rows=True)
        self.assertAlmostEqual(out["intercept"], 3)
        self.assertAlmostEqual(out["coefficients"][0], 1.6)
        self.assertAlmostEqual(out["df"], 1.8)
        self.assertAlmostEqual(out["mse"], 0.32 / 3)
        for got, expected in zip(out["residuals"], (-0.4, 0, 0.4)):
            self.assertAlmostEqual(got, expected)
        self.assertAlmostEqual(out["press"], 4.5)

    def test_constant_response(self):
        out = audit([2, 4, 0.5, 4, 4, 1, 6, 4, 1.5], 1)
        self.assertAlmostEqual(out["intercept"], 4)
        self.assertAlmostEqual(out["mse"], 0)

    def test_file_matches_buffer(self):
        with tempfile.TemporaryDirectory(dir=".") as folder:
            path = Path(folder) / "example"
            generate(path, 20, 2, 51, 0)
            with path.open("rb") as source:
                source.seek(24)
                flat = struct.unpack("<80d", source.read())
            from_file = audit_file(path, rows=True)
            from_buffer = audit(flat, 2, rows=True)
            for key in ("intercept", "df", "press", "gcv", "mse"):
                self.assertTrue(math.isclose(from_file[key], from_buffer[key]))
            self.assertEqual(from_file["residuals"], from_buffer["residuals"])
            self.assertEqual(from_file["leverage"], from_buffer["leverage"])

    def test_rejects_negative_weights(self):
        with self.assertRaises(ValueError):
            audit([1, 2, -1, 3, 4, 2], 1)

    def test_large_zero_offset_and_affine_unit_roundtrip(self):
        records = [
            (-2.0, 1.0, 1.0, 1.0),
            (-1.0, 2.0, 3.0, 1.0),
            (0.0, 0.0, 4.0, 1.0),
            (1.0, 3.0, 5.0, 1.0),
            (2.0, -1.0, 6.0, 1.0),
            (3.0, 2.0, 8.0, 1.0),
        ]
        flat = [value for row in records for value in row]
        original = audit(flat, 2, 0.2, rows=True)

        shifted = []
        for x0, x1, y, weight in records:
            shifted.extend((x0 + 1.0e9, x1 - 1.0e12, y, weight))
        shifted_out = audit(shifted, 2, 0.2, rows=True)
        self.assertAlmostEqual(shifted_out["intercept"],
                               original["intercept"] - 1.0e9 * original["coefficients"][0]
                               + 1.0e12 * original["coefficients"][1], places=6)
        for got, expected in zip(shifted_out["coefficients"], original["coefficients"]):
            self.assertAlmostEqual(got, expected, places=10)
        for got, expected in zip(shifted_out["residuals"], original["residuals"]):
            self.assertAlmostEqual(got, expected, places=10)

        scales = (1000.0, 0.5)
        offsets = (1.0e6, 500.0)
        converted = []
        for x0, x1, y, weight in records:
            converted.extend((
                scales[0] * x0 + offsets[0],
                scales[1] * x1 + offsets[1],
                y,
                weight,
            ))
        converted_out = audit(converted, 2, 0.2, rows=True)
        mapped_coefficients = [
            scales[j] * converted_out["coefficients"][j] for j in range(2)
        ]
        mapped_intercept = (
            converted_out["intercept"]
            + sum(converted_out["coefficients"][j] * offsets[j] for j in range(2))
        )
        for got, expected in zip(mapped_coefficients, original["coefficients"]):
            self.assertAlmostEqual(got, expected, places=10)
        self.assertAlmostEqual(mapped_intercept, original["intercept"], places=10)
        for got, expected in zip(converted_out["residuals"], original["residuals"]):
            self.assertAlmostEqual(got, expected, places=10)

    def test_isotropic_rotation_preserves_predictions(self):
        records = [
            (-2.0, 1.0, 1.0, 1.0),
            (-1.0, 2.0, 3.0, 1.0),
            (0.0, 0.0, 4.0, 1.0),
            (1.0, 3.0, 5.0, 1.0),
            (2.0, -1.0, 6.0, 1.0),
            (3.0, 2.0, 8.0, 1.0),
        ]
        flat = [value for row in records for value in row]
        original = audit(flat, 2, 0.2, units="isotropic", rows=True)

        angle = 0.73
        cosine, sine = math.cos(angle), math.sin(angle)
        translation = (1000.0, -2000.0)
        rotated = []
        for x0, x1, y, weight in records:
            rotated.extend((
                cosine * x0 - sine * x1 + translation[0],
                sine * x0 + cosine * x1 + translation[1],
                y,
                weight,
            ))
        rotated_out = audit(rotated, 2, 0.2, units="isotropic", rows=True)

        mapped_coefficients = [
            cosine * rotated_out["coefficients"][0] + sine * rotated_out["coefficients"][1],
            -sine * rotated_out["coefficients"][0] + cosine * rotated_out["coefficients"][1],
        ]
        mapped_intercept = (
            rotated_out["intercept"]
            + sum(rotated_out["coefficients"][j] * translation[j] for j in range(2))
        )
        for got, expected in zip(mapped_coefficients, original["coefficients"]):
            self.assertAlmostEqual(got, expected, places=12)
        self.assertAlmostEqual(mapped_intercept, original["intercept"], places=10)
        for got, expected in zip(rotated_out["residuals"], original["residuals"]):
            self.assertAlmostEqual(got, expected, places=12)
        self.assertAlmostEqual(rotated_out["df"], original["df"], places=12)
        self.assertAlmostEqual(rotated_out["press"], original["press"], places=10)

    def test_weight_scale_and_shard_sizes_are_consistent(self):
        flat = [-1, 1, 1, 0, 3, 1, 1, 5, 1]
        reference = audit(flat, 1, 0.25, rows=True)

        for scale in (2.0, 10.0, 1000.0):
            scaled = []
            for i in range(0, len(flat), 3):
                scaled.extend((flat[i], flat[i + 1], flat[i + 2] * scale))
            out = audit(scaled, 1, 0.25, rows=True)
            self.assertAlmostEqual(out["intercept"], reference["intercept"], places=12)
            self.assertAlmostEqual(out["coefficients"][0],
                                   reference["coefficients"][0], places=12)
            self.assertAlmostEqual(out["df"], reference["df"], places=12)
            self.assertAlmostEqual(out["mse"], reference["mse"], places=12)
            self.assertAlmostEqual(out["press"], reference["press"], places=10)
            for got, expected in zip(out["residuals"], reference["residuals"]):
                self.assertAlmostEqual(got, expected, places=12)
            for got, expected in zip(out["leverage"], reference["leverage"]):
                self.assertAlmostEqual(got, expected, places=12)

        for shard_rows in (1, 2, 7, 4096):
            out = audit(flat, 1, 0.25, shard_rows=shard_rows, rows=True)
            self.assertEqual(out["residuals"], reference["residuals"])
            self.assertEqual(out["leverage"], reference["leverage"])
            self.assertAlmostEqual(out["press"], reference["press"], places=12)

    def test_zero_weight_rows_have_no_summary_effect(self):
        flat = [-1, 1, 1, 0, 3, 1, 1, 5, 1]
        reference = audit(flat, 1, 0.25, rows=True)
        with_zero_rows = flat + [10, 100, 0, -20, 50, 0]
        out = audit(with_zero_rows, 1, 0.25, rows=True)

        self.assertEqual(len(out["residuals"]), 5)
        self.assertEqual(out["leverage"][3:], [0.0, 0.0])
        self.assertAlmostEqual(out["residuals"][3], 81.0)
        self.assertAlmostEqual(out["residuals"][4], 79.0)
        for key in ("intercept", "df", "mse", "press", "gcv"):
            self.assertAlmostEqual(out[key], reference[key], places=12)
        for got, expected in zip(out["residuals"][:3], reference["residuals"]):
            self.assertAlmostEqual(got, expected, places=12)

    def test_constant_duplicate_and_single_positive_remain_reliable(self):
        constant = [5, 0, 10, 1, 5, 1, 12, 1, 5, 2, 14, 1]
        constant_out = audit(constant, 2, 0.2, rows=True)
        self.assertEqual(constant_out["coefficients"][0], 0.0)
        self.assertTrue(all(math.isfinite(value) for value in constant_out["residuals"]))
        self.assertTrue(math.isfinite(constant_out["press"]))

        duplicate = [1, 1, 10, 1, 2, 2, 12, 1, 3, 3, 14, 1]
        duplicate_out = audit(duplicate, 2, 1e-8, rows=True)
        self.assertTrue(all(math.isfinite(value) for value in duplicate_out["residuals"]))
        self.assertTrue(all(math.isfinite(value) for value in duplicate_out["leverage"]))
        self.assertTrue(duplicate_out["press"] is None or math.isfinite(duplicate_out["press"]))

        single_positive = [1, 2, 3, 1, 4, 5, 6, 0]
        single_out = audit(single_positive, 2, 0.2, rows=True)
        self.assertEqual(single_out["positive"], 1)
        self.assertIsNone(single_out["press"])
        self.assertIsNone(single_out["gcv"])
        self.assertEqual(single_out["leverage"][1], 0.0)


if __name__ == "__main__":
    unittest.main()
