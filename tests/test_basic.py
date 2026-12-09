import struct
import tempfile
import unittest
from pathlib import Path

from demingstat import audit, audit_file


class BasicAudit(unittest.TestCase):
    def test_two_points_on_a_line(self):
        report = audit([0, 1, 1, 2, 5, 1], shard_rows=1)
        self.assertEqual(report, dict(ok=True, n=2, positive=2, slope=2.0, intercept=1.0,
                                      orth_rmse=0.0, pearson_r=1.0, var_explained=1.0))

    def test_weighted_line_from_file(self):
        payload = struct.pack("<8sQQddddddddd", b"DEMG01\0\0", 3, 0,
                              1, 2, 2, 3, 6, 1, 5, 10, 1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pairs.bin"
            path.write_bytes(payload)
            self.assertEqual(audit_file(path), dict(ok=True, n=3, positive=3, slope=2.0,
                                                    intercept=0.0, orth_rmse=0.0,
                                                    pearson_r=1.0, var_explained=1.0))
