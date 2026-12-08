import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def crc(b):
    return zlib.crc32(b) & 0xFFFFFFFF


def make_simple_cbz():
    # {"age": 42, "name": "alice"}
    body = b"\xa2" + b"\x63age" + b"\x18\x2a" + b"\x64name" + b"\x65alice"
    frm = struct.pack("<4sHHIII", b"CFRM", 0, 0, len(body), len(body), crc(body)) + body
    hdr_no = struct.pack("<4sHHIII", b"CBZ4", 4, 0, 1, 1024, 0)
    return hdr_no + struct.pack("<I", crc(hdr_no)) + frm, len(body)


class TestBasic(unittest.TestCase):
    def test_valid_simple_map(self):
        blob, blen = make_simple_cbz()
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ok.cbz"
            p.write_bytes(blob)
            r = subprocess.run([str(ROOT / "cborz"), "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"])
            self.assertEqual(d["frames"], 1)
            self.assertEqual(d["items"], 5)
            self.assertEqual(d["total_bytes"], blen)


if __name__ == "__main__":
    unittest.main()
