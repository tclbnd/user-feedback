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
            bad = Path(td) / "bad.bcz"
            bad.write_bytes(b"NOPE" + b"\x00" * 24)
            r = subprocess.run([str(ROOT / "bencodez_asan"), "decode", str(bad)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertNotIn("Sanitizer", r.stderr)
            d = json.loads(r.stdout)
            self.assertFalse(d["ok"])
            self.assertEqual(d["error"], "BAD_MAGIC")

            body = b"li1e2:hie"
            frm = struct.pack("<4sHHIII", b"BFRM", 0, 0, len(body), len(body), zlib.crc32(body) & 0xFFFFFFFF) + body
            hdr_no = struct.pack("<4sHHIII", b"BCZ2", 2, 0, 1, 1024, 0)
            ok = Path(td) / "ok.bcz"
            ok.write_bytes(hdr_no + struct.pack("<I", zlib.crc32(hdr_no) & 0xFFFFFFFF) + frm)
            r2 = subprocess.run([str(ROOT / "bencodez_asan"), "decode", str(ok)], capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertNotIn("Sanitizer", r2.stderr)


if __name__ == "__main__":
    unittest.main()
