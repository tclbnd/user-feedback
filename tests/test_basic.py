import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def make_simple_bcz():
    body = b"d3:agei42e4:name5:alicee"
    frm = struct.pack("<4sHHIII", b"BFRM", 0, 0, len(body), len(body), zlib.crc32(body) & 0xFFFFFFFF) + body
    hdr_no = struct.pack("<4sHHIII", b"BCZ2", 2, 0, 1, 1024, 0)
    hdr = hdr_no + struct.pack("<I", zlib.crc32(hdr_no) & 0xFFFFFFFF)
    return hdr + frm


class TestBasic(unittest.TestCase):
    def test_valid_simple_dict(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ok.bcz"
            p.write_bytes(make_simple_bcz())
            r = subprocess.run([str(ROOT / "bencodez"), "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"])
            self.assertEqual(d["frames"], 1)
            self.assertEqual(d["nodes"], 5)


if __name__ == "__main__":
    unittest.main()
