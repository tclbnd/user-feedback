import struct
import unittest
import zlib

from vblekit.vble import VbleError, parse


def pack(w, h, pkts):
    return (b"VBLESEQ0" + struct.pack("<HHH", w, h, len(pkts))
            + b"".join(struct.pack("<I", len(p)) + p for p in pkts))


class BasicTests(unittest.TestCase):
    def test_all_zero_frame(self):
        # 2x2 YUV420P = 4+1+1 = 6 pixels, 6 one-bits -> 0x3F (or 0xFF)
        pkt = struct.pack("<I", 1) + bytes([0xFF])
        out = parse(pack(2, 2, [pkt]))
        self.assertTrue(out["frames"][0]["ok"])
        self.assertEqual(out["frames"][0]["crc32"], "%08x" % zlib.crc32(bytes(6)))

    def test_bad_magic(self):
        with self.assertRaises(VbleError):
            parse(b"NOTVBLE!" + bytes(16))


if __name__ == "__main__":
    unittest.main()
