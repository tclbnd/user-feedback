from array import array
from pathlib import Path
import unittest

from locregstat import audit, audit_file


class SmoothTests(unittest.TestCase):
    def test_constant_response(self):
        report = audit(array("d", [0, 4, 1, 1, 4, 2, 2, 4, 1]),
                       bandwidth=1, grid_points=3)
        self.assertEqual(report["positive"], 3)
        self.assertEqual(report["grid"], [[0, 4, 4], [1, 4, 4], [2, 4, 4]])

    def test_binary_example(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "readings.bin"
        report = audit_file(path, bandwidth=1, grid_points=3)
        self.assertEqual((report["n"], report["positive"]), (6, 5))
        self.assertEqual([point[0] for point in report["grid"]], [0, 2, 4])
