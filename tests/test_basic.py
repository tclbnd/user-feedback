import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "tarpack"


def make_ark(entries):
    hdr12 = b"ARK3" + struct.pack("<HHI", 3, 0, len(entries))
    out = bytearray(hdr12 + struct.pack("<I", zlib.crc32(hdr12) & 0xFFFFFFFF))
    for name, link, raw, comp, method, etype in entries:
        h = bytearray(128)
        h[:len(name)] = name
        h[64:64 + len(link)] = link
        oct_s = f"{len(raw):011o}".encode("ascii")
        h[96:96 + len(oct_s)] = oct_s
        struct.pack_into("<IBBHII", h, 108, len(comp), method, etype, 0, zlib.crc32(raw) & 0xFFFFFFFF, 0)
        struct.pack_into("<I", h, 124, zlib.crc32(h[:124]) & 0xFFFFFFFF)
        out += h + comp
    return bytes(out)


class TestBasic(unittest.TestCase):
    def test_store_archive(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ok.ark"
            p.write_bytes(make_ark([
                (b"dir1", b"", b"", b"", 0, ord("5")),
                (b"dir1/hello.txt", b"", b"hello world", b"hello world", 0, ord("0")),
            ]))
            r = subprocess.run([str(BIN), "verify", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"])
            self.assertEqual(d["entries"], 2)
            self.assertEqual(d["total_bytes"], 11)


if __name__ == "__main__":
    unittest.main()
