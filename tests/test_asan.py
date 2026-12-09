import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

BIN = Path("./ebpfchk_asan").resolve()


class TestAsan(unittest.TestCase):
    def test_malformed_lz77_no_oob(self):
        mdef = struct.pack("<IIII", 2, 4, 4, 4)
        raw_expect = struct.pack("<I", 1) + struct.pack("<I", 0) + b"ABCD"
        # Truncated literal token and invalid back-reference distance
        bad_comp = bytes([0x80, 0x04, 0x00])
        sec1 = struct.pack("<BBHHIIII", 2, 0, 0, 2, 16, 16, zlib.crc32(mdef) & 0xFFFFFFFF, 1) + b"m1" + mdef
        sec2 = struct.pack("<BBHHIIII", 3, 1, 0, 2, len(raw_expect), len(bad_comp), zlib.crc32(raw_expect) & 0xFFFFFFFF, 1) + b"d1" + bad_comp
        prog = struct.pack("<BBhi", 0xB7, 0, 0, 0) + struct.pack("<BBhi", 0x95, 0, 0, 0)
        sec3 = struct.pack("<BBHHIIII", 1, 0, 0, 2, 16, 16, zlib.crc32(prog) & 0xFFFFFFFF, 0) + b"p1" + prog
        blob = b"EBPF01\x00\x00" + struct.pack("<II", 3, 0) + sec1 + sec2 + sec3
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "oob.ebpf"
            fp.write_bytes(blob)
            r = subprocess.run([str(BIN), "verify", str(fp)], capture_output=True, text=True, check=False)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertNotIn("AddressSanitizer", r.stderr)
            self.assertNotIn("UndefinedBehaviorSanitizer", r.stderr)
            d = json.loads(r.stdout.strip())
            self.assertEqual(d["error"], "BAD_BITSTREAM")


if __name__ == "__main__":
    unittest.main()
