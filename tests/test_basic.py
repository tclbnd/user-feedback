from array import array
from pathlib import Path
import unittest

from mstat import audit, audit_file


class Basic(unittest.TestCase):
    def test_symmetric_sample(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "readings.bin"
        memory = audit(array("d", [-2, 1, 0, 1, 2, 1, 400, 0]))
        file = audit_file(path, shard_rows=1)
        self.assertEqual((memory["n"], memory["positive"], memory["median"], memory["mad"]), (4, 3, 0, 2))
        self.assertEqual(memory, file)

    def test_constant_sample(self):
        result = audit([17, 2, 17, 1])
        self.assertEqual(result["median"], 17)
        self.assertEqual(result["mad"], 0)
        self.assertEqual(result["huber_location"], 17)
        self.assertEqual(result["huber_scale"], 0)
        self.assertIsNone(result["standard_deviation_ratio"])
