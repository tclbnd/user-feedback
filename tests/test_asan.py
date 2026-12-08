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
            bad = Path(td) / "bad.zar"
            bad.write_bytes(b"NOPE" + b"\x00" * 32)
            r = subprocess.run([str(ROOT / "zarpack_asan"), "decode", str(bad)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertNotIn("Sanitizer", r.stderr)
            d = json.loads(r.stdout)
            self.assertFalse(d["ok"])
            self.assertEqual(d["error"], "BAD_MAGIC")

            path = b"a.txt"
            data = b"asan-ok"
            ent = struct.pack("<4sBBHHHIIQI", b"ZENT", 1, 0, 0o644, len(path), 0, len(data), len(data), 100, zlib.crc32(data) & 0xFFFFFFFF) + path + data
            hdr_no = struct.pack("<4sHHIIIQ", b"ZAR5", 5, 0, 1, 1024 * 1024, 4, 0)
            ok = Path(td) / "ok.zar"
            ok.write_bytes(hdr_no + struct.pack("<I", zlib.crc32(hdr_no) & 0xFFFFFFFF) + ent)
            r2 = subprocess.run([str(ROOT / "zarpack_asan"), "decode", str(ok)], capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertNotIn("Sanitizer", r2.stderr)


if __name__ == "__main__":
    unittest.main()
