from array import array
from pathlib import Path
import json
import struct
import subprocess
import sys
import tempfile
import unittest

import corrmat


class CorrmatTests(unittest.TestCase):
    def test_aligned(self):
        result = corrmat.summarize([1, 2, 3, 4], [3, 6, 9, 12], [1] * 4, [1] * 4)
        self.assertAlmostEqual(result["partial"], 1)
        self.assertAlmostEqual(result["spearman"], 1)
        self.assertEqual(result["concordance"], 1)

    def test_reversed(self):
        result = corrmat.summarize([1, 2, 3], [10, 9, 8], [1] * 3, [0] * 3)
        self.assertAlmostEqual(result["partial"], -1)
        self.assertAlmostEqual(result["spearman"], -1)
        self.assertEqual(result["concordance"], 0)

    def test_group_endpoints(self):
        result = corrmat.summarize([1, 2, 10, 12], [10, 11, 1, 3], [2] * 4, [1, 1, 2, 2])
        self.assertAlmostEqual(result["partial"], 1)
        self.assertGreater(result["concordance"], 0)
        self.assertLess(result["concordance"], 1)

    def test_invalid(self):
        for weights in ([2], [0, 0], [2, -1], [2, float("inf")]):
            with self.subTest(weights=weights), self.assertRaises(ValueError):
                corrmat.summarize([1, 2], [1, 3], weights, [1, 1])

    def test_binary_readonly(self):
        with tempfile.TemporaryDirectory(dir=".") as directory:
            path = Path(directory) / "replay.cm"
            columns = [array("d", [1, 2]), array("d", [2, 5]), array("d", [3, 3]), array("I", [0, 0])]
            path.write_bytes(struct.pack("<4sI", b"CM01", 2) + b"".join(c.tobytes() for c in columns))
            result = subprocess.run([sys.executable, "-B", "corrmat.py", "audit", str(path)],
                                    check=True, text=True, capture_output=True)
            self.assertEqual(json.loads(result.stdout)["n_effective"], 2)


if __name__ == "__main__":
    unittest.main()
