import struct
import tempfile
import unittest
from pathlib import Path

import rankstat


class RankBasic(unittest.TestCase):
    def test_fully_ordered_unit_weights(self):
        result = rankstat.audit([0, 0, 1, 1, 1, 1, 2, 2, 1])
        self.assertAlmostEqual(result["rho_s"], 1)
        self.assertEqual(result["median_delta"], 0)
        self.assertEqual(result["positive"], 3)

    def test_file_and_buffer_agree(self):
        rows = [1, 8, 1, 3, 4, 1, 8, 1, 1]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "scores.bin"
            path.write_bytes(rankstat.HEADER.pack(rankstat.MAGIC, 3, 0) + struct.pack("<9d", *rows))
            self.assertEqual(rankstat.audit_file(path), rankstat.audit(rows))

    def test_partial_triple(self):
        with self.assertRaises(ValueError):
            rankstat.audit([1, 2])


if __name__ == "__main__":
    unittest.main()
