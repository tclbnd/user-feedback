import struct
import unittest
import zlib

from rscckit.rscc import RsccError, parse


def pack(w, h, bpp, pkts):
    return (b"RSCCSEQ0" + struct.pack("<HHBH", w, h, bpp, len(pkts))
            + b"".join(struct.pack("<I", len(p)) + p for p in pkts))


class BasicTests(unittest.TestCase):
    def test_single_raw_square_tile(self):
        # 2x2 8bpp full tile of identical bytes (0x33) -> same CRC top-down or bottom-up
        pkt = struct.pack("<HHHHH", 1, 0, 2, 0, 2) + bytes([4, 0x33, 0x33, 0x33, 0x33])
        out = parse(pack(2, 2, 8, [pkt]))
        f0 = out["frames"][0]
        self.assertTrue(f0["ok"] and f0["emitted"] and f0["keyframe"])
        self.assertEqual(f0["crc32"], "%08x" % zlib.crc32(bytes([0x33] * 4)))

    def test_bad_magic(self):
        with self.assertRaises(RsccError):
            parse(b"NOTRSCC!" + bytes(20))


if __name__ == "__main__":
    unittest.main()
