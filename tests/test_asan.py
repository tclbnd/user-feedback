import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestAsan(unittest.TestCase):
    def test_asan_rejects_bad_magic_and_accepts_valid(self):
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.cbz"
            bad.write_bytes(b"NOPE" + b"\x00" * 24)
            r = subprocess.run([str(ROOT / "cborz_asan"), "decode", str(bad)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertNotIn("Sanitizer", r.stderr)
            self.assertEqual(json.loads(r.stdout)["error"], "BAD_MAGIC")

            body = b"\x83\x01\x62hi\xf5"
            c = lambda b: zlib.crc32(b) & 0xFFFFFFFF
            frm = struct.pack("<4sHHIII", b"CFRM", 0, 0, len(body), len(body), c(body)) + body
            hdr_no = struct.pack("<4sHHIII", b"CBZ4", 4, 0, 1, 1024, 0)
            ok = Path(td) / "ok.cbz"
            ok.write_bytes(hdr_no + struct.pack("<I", c(hdr_no)) + frm)
            r2 = subprocess.run([str(ROOT / "cborz_asan"), "decode", str(ok)], capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            self.assertNotIn("Sanitizer", r2.stderr)
