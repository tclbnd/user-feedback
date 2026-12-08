import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestAsan(unittest.TestCase):
    def test_asan_bad_magic_and_valid(self):
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.wpk"
            bad.write_bytes(b"NOPE" + b"\x00" * 32)
            r = subprocess.run([str(ROOT / "walpack_asan"), "decode", str(bad)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertNotIn("Sanitizer", r.stderr)
            d = json.loads(r.stdout)
            self.assertFalse(d["ok"])
            self.assertEqual(d["error"], "BAD_MAGIC")

            rec = struct.pack("<IBBH", 0, 1, 3, 4) + b"key" + b"data"
            seg = struct.pack("<4sIIII", b"SGMT", 0, 0, len(rec), zlib.crc32(rec) & 0xFFFFFFFF) + rec
            idx = struct.pack("<QQIIIHH", 1, 1, 32, len(rec), len(rec), 0, 1)
            hdr_no = struct.pack("<4sHHIQII", b"WPK4", 4, 0, 1, 32 + len(seg), len(idx), 0)
            ok = Path(td) / "ok.wpk"
            ok.write_bytes(hdr_no + struct.pack("<I", zlib.crc32(hdr_no) & 0xFFFFFFFF) + seg + idx)
            r2 = subprocess.run([str(ROOT / "walpack_asan"), "decode", str(ok)], capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertNotIn("Sanitizer", r2.stderr)


if __name__ == "__main__":
    unittest.main()
