import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def crc(b):
    return zlib.crc32(b) & 0xFFFFFFFF


def make_simple_dfp():
    base = bytes(range(64)) * 2
    ops = bytes([0x01, 0x00, 0x20]) + bytes([0x02, 0x04]) + bytes([0x03, 0x08])
    ins = b"MORE"
    target = base[0:32] + ins + b"\x00" * 8
    hdr_no = struct.pack("<4sHHIIIII", b"DFP2", 2, 0, 1, len(base), 65536, 65536, 0)
    hdr = hdr_no + struct.pack("<I", crc(hdr_no))
    blk = struct.pack("<4sII", b"DBAS", len(base), crc(base)) + base
    rec = struct.pack(
        "<4sHHIIIIIIII", b"DPAT", 0, 0, 7, 0, 3, len(ops), len(ins), len(ins), len(target), crc(target)
    ) + ops + ins
    return hdr + blk + rec, len(target)


class TestBasic(unittest.TestCase):
    def test_apply_single_patch(self):
        blob, tlen = make_simple_dfp()
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ok.dfp"
            p.write_bytes(blob)
            r = subprocess.run([str(ROOT / "diffpack"), "apply", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"])
            self.assertEqual(d["patches"], 1)
            self.assertEqual(d["ops"], 3)
            self.assertEqual(d["total_bytes"], tlen)


if __name__ == "__main__":
    unittest.main()
