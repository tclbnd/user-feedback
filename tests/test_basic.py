import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path


def make_pkg(msgs):
    out = bytearray(struct.pack("<8sII", b"DNSW01\x00\x00", len(msgs), 0))
    for i, m in enumerate(msgs):
        out += struct.pack("<HHII", 0, len(m), 100 + i, zlib.crc32(m) & 0xFFFFFFFF) + m
    return bytes(out)


class BasicDnsWireTests(unittest.TestCase):
    def test_valid_query_and_a_answer(self):
        q = b"\x03www\x07example\x03com\x00" + struct.pack(">HH", 1, 1)
        a = b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 60, 4) + b"\x5d\xb8\xd8\x22"
        msg = struct.pack(">HHHHHH", 0x1234, 0x8180, 1, 1, 0, 0) + q + a
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "ok.dnsw"
            p.write_bytes(make_pkg([msg]))
            r = subprocess.run(["./dnswire", "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"])
            self.assertEqual(d["packets"], 1)
            self.assertEqual(d["questions"], 1)
            self.assertEqual(d["records"], 1)

    def test_bad_magic_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bad.dnsw"
            p.write_bytes(b"NOPE0000" + b"\x00" * 16)
            r = subprocess.run(["./dnswire", "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertEqual(json.loads(r.stdout)["error"], "BAD_MAGIC")


if __name__ == "__main__":
    unittest.main()
