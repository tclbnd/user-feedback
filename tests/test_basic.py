import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def make_simple_pcx():
    pkt_payload = b"hello-ethernet-frame-0123456789"
    pkt = struct.pack("<QHHIII", 1000, 1, 0, len(pkt_payload), len(pkt_payload), 0) + pkt_payload
    blk_crc = zlib.crc32(pkt) & 0xFFFFFFFF
    blk = struct.pack("<4sHHIIII", b"PKBK", 0, 0, len(pkt), len(pkt), 1, blk_crc) + pkt
    hdr_no_crc = struct.pack("<4sHHIIIQ", b"PCX3", 3, 0, 1500, 1, 16, 0)
    hdr = hdr_no_crc + struct.pack("<I", zlib.crc32(hdr_no_crc) & 0xFFFFFFFF)
    return hdr + blk


class TestBasic(unittest.TestCase):
    def test_valid_raw_packet(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ok.pcx"
            p.write_bytes(make_simple_pcx())
            r = subprocess.run([str(ROOT / "netpcap"), "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"])
            self.assertEqual(d["blocks"], 1)
            self.assertEqual(d["packets"], 1)
            self.assertEqual(d["reassembled"], 0)


if __name__ == "__main__":
    unittest.main()
