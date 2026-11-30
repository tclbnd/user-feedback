import struct
import unittest
import zlib

from cscdkit.cscd import CscdError, parse


def pack(w, h, bpp, pkts):
    return (b"CSCDSEQ0" + struct.pack("<HHBH", w, h, bpp, len(pkts))
            + b"".join(struct.pack("<I", len(p)) + p for p in pkts))


class BasicTests(unittest.TestCase):
    def test_solid_zlib_keyframe(self):
        # 4x2 32bpp solid frame (already 4-byte aligned, symmetric vertically)
        raw = bytes([0x22] * (4 * 2 * 4))
        pkt = bytes([0x03, 0x00]) + zlib.compress(raw)
        out = parse(pack(4, 2, 32, [pkt]))
        f0 = out["frames"][0]
        self.assertTrue(f0["ok"] and f0["keyframe"])
        self.assertEqual(f0["mode"], "zlib")
        self.assertEqual(f0["crc32"], "%08x" % zlib.crc32(raw))

    def test_bad_magic(self):
        with self.assertRaises(CscdError):
            parse(b"NOTCSCD!" + bytes(20))


if __name__ == "__main__":
    unittest.main()
