import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

BIN = Path("./ziphard_asan").resolve()


class TestAsan(unittest.TestCase):
    def test_valid_small_asan(self):
        raw = b"abcdef"
        crc = zlib.crc32(raw) & 0xFFFFFFFF
        nb = b"a.txt"
        out = bytearray(b"ZPHD01\x00\x00")
        out += struct.pack("<4sBBHIIII", b"LFH1", 0, 0, len(nb), len(raw), len(raw), crc, 0) + nb + raw
        cd_off = len(out)
        cd = struct.pack("<4sBBHIIIQI", b"CDH1", 0, 0, len(nb), len(raw), len(raw), crc, 8, 0) + nb
        out += cd + struct.pack("<4sIQII", b"ZPEO", 1, cd_off, len(cd), 0)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.zph"
            p.write_bytes(bytes(out))
            r = subprocess.run([str(BIN), "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stderr, "")
            self.assertTrue(json.loads(r.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
