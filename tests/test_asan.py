import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path


class AsanDnsWireTests(unittest.TestCase):
    def test_self_pointer_loop_no_hang(self):
        # Question name at offset 12 is pointer 0xC0 0x0C pointing to itself!
        msg = struct.pack(">HHHHHH", 1, 0x0100, 1, 0, 0, 0) + b"\xc0\x0c\x00\x01\x00\x01"
        pkg = struct.pack("<8sII", b"DNSW01\x00\x00", 1, 0) + struct.pack("<HHII", 0, len(msg), 1, zlib.crc32(msg) & 0xFFFFFFFF) + msg
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "loop.dnsw"
            p.write_bytes(pkg)
            r = subprocess.run(["./dnswire_asan", "decode", str(p)], capture_output=True, text=True, timeout=5)
            self.assertEqual(r.returncode, 1)
            self.assertEqual(json.loads(r.stdout)["error"], "BAD_POINTER")


if __name__ == "__main__":
    unittest.main()
