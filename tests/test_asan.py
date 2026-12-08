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
            bad = Path(td) / "bad.dfp"
            bad.write_bytes(b"NOPE" + b"\x00" * 40)
            r = subprocess.run([str(ROOT / "diffpack_asan"), "apply", str(bad)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertNotIn("Sanitizer", r.stderr)
            self.assertEqual(json.loads(r.stdout)["error"], "BAD_MAGIC")

            base = b"abcdefgh" * 4
            ops = bytes([0x01, 0x00, 0x10]) + bytes([0x03, 0x04])
            target = base[0:16] + b"\x00" * 4
            c = lambda b: zlib.crc32(b) & 0xFFFFFFFF
            hdr_no = struct.pack("<4sHHIIIII", b"DFP2", 2, 0, 1, len(base), 4096, 4096, 0)
            blob = (
                hdr_no
                + struct.pack("<I", c(hdr_no))
                + struct.pack("<4sII", b"DBAS", len(base), c(base))
                + base
                + struct.pack("<4sHHIIIIIIII", b"DPAT", 0, 0, 1, 0, 2, len(ops), 0, 0, len(target), c(target))
                + ops
            )
            ok = Path(td) / "ok.dfp"
            ok.write_bytes(blob)
            r2 = subprocess.run([str(ROOT / "diffpack_asan"), "apply", str(ok)], capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            self.assertNotIn("Sanitizer", r2.stderr)
