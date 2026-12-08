import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rpccodec"


def leb(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            b |= 0x80
        out.append(b)
        if not n:
            return bytes(out)


def tlv(tag: int, body: bytes) -> bytes:
    return bytes([tag]) + leb(len(body)) + body


def pack_rpk(frames):
    hdr12 = b"RPK2" + struct.pack("<HHI", 2, 0, len(frames))
    out = bytearray(hdr12 + struct.pack("<I", zlib.crc32(hdr12) & 0xFFFFFFFF))
    for raw, comp, codec in frames:
        crc = zlib.crc32(raw) & 0xFFFFFFFF
        out += struct.pack("<IIBBHI", len(raw), len(comp), codec, 0, 0, crc)
        out += comp
    return bytes(out)


class TestBasic(unittest.TestCase):
    def test_raw_map_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ok.rpk"
            mbody = tlv(3, b"k1") + tlv(1, struct.pack("<q", 42)) + tlv(3, b"k2") + tlv(3, b"hello")
            payload = tlv(5, mbody)
            p.write_bytes(pack_rpk([(payload, payload, 0)]))
            proc = subprocess.run([str(BIN), "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            d = json.loads(proc.stdout)
            self.assertTrue(d["ok"])
            self.assertEqual(d["frames"], 1)
            self.assertEqual(d["nodes"], 5)


if __name__ == "__main__":
    unittest.main()
