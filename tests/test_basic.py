import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

BIN = Path("./msgpackx").resolve()


def make_archive(recs):
    out = bytearray(b"MPKA01\x00\x00" + struct.pack("<II", len(recs), 0))
    for codec, raw, comp in recs:
        crc = zlib.crc32(raw) & 0xFFFFFFFF
        out += struct.pack("<BBIII", codec, 0, len(raw), len(comp), crc) + comp
    return bytes(out)


class TestBasic(unittest.TestCase):
    def test_valid_canonical_map_and_array(self):
        # {"a": 1, "b": [true, "hi"]}
        raw = b"\x82\xa1a\x01\xa1b\x92\xc3\xa2hi"
        blob = make_archive([(0, raw, raw)])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ok.mpk"
            p.write_bytes(blob)
            r = subprocess.run([str(BIN), "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"])
            self.assertEqual((d["records"], d["values"]), (1, 7))

    def test_bad_magic(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.mpk"
            p.write_bytes(b"NOPE0000" + b"\x00" * 16)
            r = subprocess.run([str(BIN), "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertEqual(json.loads(r.stdout)["error"], "BAD_MAGIC")


if __name__ == "__main__":
    unittest.main()
