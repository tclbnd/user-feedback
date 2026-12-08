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


if __name__ == "__main__":
    unittest.main()
