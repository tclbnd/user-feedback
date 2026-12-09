import struct
import tempfile
import unittest
from pathlib import Path

from wassstat import audit, audit_file


class BasicAudit(unittest.TestCase):
    def test_two_separate_points(self):
        report = audit([-2, 2, 0, 3, 4, 1], shard_rows=1)
        self.assertEqual(report, dict(ok=True, n=2, positive=[1, 1],
                                      w1=5, w2=5, ks=1, shift_ratio=1))

    def test_one_shared_point_from_file(self):
        payload = struct.pack("<8sQQddqddq", b"WASS01\0\0", 2, 0, 8, 4, 0, 8, 2, 1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "shared.bin"
            path.write_bytes(payload)
            self.assertEqual(audit_file(path), dict(ok=True, n=2, positive=[1, 1],
                                                    w1=0, w2=0, ks=0, shift_ratio=None))
