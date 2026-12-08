import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def make_simple_zar():
    path = b"docs/readme.txt"
    data = b"hello zarpack archive"
    ent = struct.pack("<4sBBHHHIIQI", b"ZENT", 1, 0, 0o644, len(path), 0, len(data), len(data), 1700000000, zlib.crc32(data) & 0xFFFFFFFF) + path + data
    hdr_no = struct.pack("<4sHHIIIQ", b"ZAR5", 5, 0, 1, 1024 * 1024, 4, 0)
    hdr = hdr_no + struct.pack("<I", zlib.crc32(hdr_no) & 0xFFFFFFFF)
    return hdr + ent


class TestBasic(unittest.TestCase):
    def test_valid_single_file(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ok.zar"
            p.write_bytes(make_simple_zar())
            r = subprocess.run([str(ROOT / "zarpack"), "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"])
            self.assertEqual(d["entries"], 1)
            self.assertEqual(d["files"], 1)
            self.assertEqual(d["total_bytes"], len(b"hello zarpack archive"))


if __name__ == "__main__":
    unittest.main()
