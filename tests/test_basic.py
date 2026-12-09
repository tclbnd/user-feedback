import unittest
from pathlib import Path

from energystat import audit, audit_file


class BasicTests(unittest.TestCase):
    def test_shared_single_value(self):
        result = audit_file(Path(__file__).resolve().parents[1] / "examples" / "constant.bin")
        self.assertEqual((result["n"], result["positive"], result["energy"]), (2, 2, 0))
        self.assertIsNone(result["normalized_energy"])

    def test_one_effective_pair(self):
        result = audit([3, 2, 5, 7, 8, 0], mode="paired", shard_rows=1)
        self.assertEqual((result["mode"], result["n"], result["positive"]), ("paired", 2, 1))
        self.assertIsNone(result["distance_correlation"])
