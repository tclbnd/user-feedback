import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

BIN = Path("./msgpackx_asan").resolve()


class TestAsan(unittest.TestCase):
    def test_basic_asan(self):
        raw = b"\x81\xa1k\x2a"
        crc = zlib.crc32(raw) & 0xFFFFFFFF
        blob = b"MPKA01\x00\x00" + struct.pack("<IIBBIII", 1, 0, 0, 0, len(raw), len(raw), crc) + raw
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.mpk"
            p.write_bytes(blob)
            r = subprocess.run([str(BIN), "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stderr, "")
            self.assertTrue(json.loads(r.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
