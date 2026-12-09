import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

BIN = Path("./ziphard").resolve()


def make_archive(entries):
    out = bytearray(b"ZPHD01\x00\x00")
    cd = bytearray()
    for name, codec, raw, comp in entries:
        nb = name.encode("utf-8")
        crc = zlib.crc32(raw) & 0xFFFFFFFF
        off = len(out)
        out += struct.pack("<4sBBHIIII", b"LFH1", codec, 0, len(nb), len(raw), len(comp), crc, 0)
        out += nb + comp
        cd += struct.pack("<4sBBHIIIQI", b"CDH1", codec, 0, len(nb), len(raw), len(comp), crc, off, 0)
        cd += nb
    cd_off = len(out)
    out += cd
    out += struct.pack("<4sIQII", b"ZPEO", len(entries), cd_off, len(cd), 0)
    return bytes(out)


class TestBasic(unittest.TestCase):
    def test_valid_raw_and_lz77(self):
        # literal "abc" (tag=2), then match len=6 (tag=0x80|3=0x83), dist=3 -> "abcabcabc"
        comp = bytes([2]) + b"abc" + bytes([0x83, 0, 3])
        blob = make_archive([
            ("dir/hello.txt", 0, b"hello world", b"hello world"),
            ("dir/rep.txt", 1, b"abcabcabc", comp),
        ])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ok.zph"
            p.write_bytes(blob)
            r = subprocess.run([str(BIN), "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"])
            self.assertEqual(d["entries"], 2)
            self.assertEqual(d["raw_bytes"], 20)

    def test_bad_magic(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.zph"
            p.write_bytes(b"NOPE0000" + b"\x00" * 32)
            r = subprocess.run([str(BIN), "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertEqual(json.loads(r.stdout)["error"], "BAD_MAGIC")


if __name__ == "__main__":
    unittest.main()
