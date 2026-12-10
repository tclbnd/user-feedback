from array import array
import math
from pathlib import Path
import tempfile
import unittest

from evtstat import audit, audit_file, generate

WORK = Path(__file__).resolve().parents[1]


class ReportTests(unittest.TestCase):
    def test_even_weights(self):
        out = audit(array('d', [2, 1, 4, 1, 8, 1, 16, 1]), tail_fraction=0.5)
        self.assertEqual((out['n'], out['positive'], out['threshold']), (4, 4, 8))
        self.assertAlmostEqual(out['mean_excess'], 4.0)
        self.assertAlmostEqual(out['hill'], math.log(2) / 2)

    def test_generated_file(self):
        with tempfile.TemporaryDirectory(dir=WORK) as temp:
            path = Path(temp) / 'peaks.bin'
            generate(path, 64, 114)
            out = audit_file(path)
            self.assertEqual((out['ok'], out['n'], out['positive']), (True, 64, 61))
            self.assertGreater(out['threshold'], 4.0)

    def test_invalid_weights(self):
        with self.assertRaises(ValueError):
            audit([5, -1, 8, 1])
