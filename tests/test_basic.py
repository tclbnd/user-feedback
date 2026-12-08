import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def make_simple_wpk():
    rec = struct.pack("<IBBH", 0, 1, 4, 5) + b"k001" + b"val01"
    seg_hdr = struct.pack("<4sIIII", b"SGMT", 0, 0, len(rec), zlib.crc32(rec) & 0xFFFFFFFF)
    seg = seg_hdr + rec
    idx_off = 32 + len(seg)
    idx = struct.pack("<QQIIIHH", 10, 10, 32, len(rec), len(rec), 0, 1)
    hdr_no = struct.pack("<4sHHIQII", b"WPK4", 4, 0, 1, idx_off, len(idx), 0)
    hdr = hdr_no + struct.pack("<I", zlib.crc32(hdr_no) & 0xFFFFFFFF)
    return hdr + seg + idx


class TestBasic(unittest.TestCase):
    def test_valid_single_segment(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ok.wpk"
            p.write_bytes(make_simple_wpk())
            r = subprocess.run([str(ROOT / "walpack"), "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"])
            self.assertEqual(d["segments"], 1)
            self.assertEqual(d["records"], 1)
            self.assertEqual(d["last_lsn"], 10)


if __name__ == "__main__":
    unittest.main()
