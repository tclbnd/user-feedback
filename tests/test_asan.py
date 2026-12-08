import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestAsan(unittest.TestCase):
    def test_asan_valid_and_bad_magic(self):
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.pcx"
            bad.write_bytes(b"NOPE" + b"\x00" * 32)
            r = subprocess.run([str(ROOT / "netpcap_asan"), "decode", str(bad)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertNotIn("Sanitizer", r.stderr)
            d = json.loads(r.stdout)
            self.assertFalse(d["ok"])
            self.assertEqual(d["error"], "BAD_MAGIC")

            pkt_payload = b"asan-smoke-packet-data"
            pkt = struct.pack("<QHHIII", 500, 101, 0, len(pkt_payload), len(pkt_payload), 0) + pkt_payload
            blk = struct.pack("<4sHHIIII", b"PKBK", 0, 0, len(pkt), len(pkt), 1, zlib.crc32(pkt) & 0xFFFFFFFF) + pkt
            hdr_no = struct.pack("<4sHHIIIQ", b"PCX3", 3, 0, 1500, 1, 8, 0)
            ok = Path(td) / "ok.pcx"
            ok.write_bytes(hdr_no + struct.pack("<I", zlib.crc32(hdr_no) & 0xFFFFFFFF) + blk)
            r2 = subprocess.run([str(ROOT / "netpcap_asan"), "decode", str(ok)], capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertNotIn("Sanitizer", r2.stderr)


if __name__ == "__main__":
    unittest.main()
