import math
from pathlib import Path
import tempfile
import unittest

from circstat import audit, audit_file, generate


class Basic(unittest.TestCase):
    def test_quadrant(self):
        result = audit([0, 1, math.pi / 2, 1])
        self.assertAlmostEqual(result["R_bar"], math.sqrt(0.5))
        self.assertAlmostEqual(result["mean_angle"], math.pi / 4)
        self.assertAlmostEqual(result["V"], 1 - math.sqrt(0.5))
        self.assertAlmostEqual(result["R2_bar"], 0)

    def test_capture_and_invalid_input(self):
        with tempfile.TemporaryDirectory(dir=".") as folder:
            path = generate(Path(folder) / "sample.bin", 33)
            self.assertEqual(audit_file(path)["n"], 33)
        with self.assertRaises(ValueError):
            audit([1, -1])
