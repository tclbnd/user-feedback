import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path


def make_pkg(records):
    out = bytearray(struct.pack("<8sII", b"ASNP01\x00\x00", len(records), 0))
    for codec, raw, comp in records:
        crc = zlib.crc32(raw) & 0xFFFFFFFF
        out += struct.pack("<BBIII", codec, 0, len(raw), len(comp), crc) + comp
    return bytes(out)


class BasicAsnPackTests(unittest.TestCase):
    def test_valid_uncompressed_der(self):
        # SEQUENCE { BOOLEAN true, INTEGER 42, NULL }
        der = b"\x30\x08\x01\x01\xff\x02\x01\x2a\x05\x00"
        pkg = make_pkg([(0, der, der)])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "ok.asnp"
            p.write_bytes(pkg)
            r = subprocess.run(["./asnpack", "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"])
            self.assertEqual(d["records"], 1)
            self.assertEqual(d["nodes"], 4)
            self.assertEqual(d["raw_bytes"], len(der))

    def test_bad_magic_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bad.asnp"
            p.write_bytes(b"NOPE0000" + b"\x00" * 16)
            r = subprocess.run(["./asnpack", "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertEqual(json.loads(r.stdout)["error"], "BAD_MAGIC")


if __name__ == "__main__":
    unittest.main()
