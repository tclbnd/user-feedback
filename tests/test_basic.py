import struct
import unittest
import zlib

from vixlkit.vixl import VixlError, parse


def pack(w, h, pkts):
    return (b"VIXLSEQ0" + struct.pack("<HHH", w, h, len(pkts))
            + b"".join(struct.pack("<I", len(p)) + p for p in pkts))


class BasicTests(unittest.TestCase):
    def test_zero_frame(self):
        out = parse(pack(4, 2, [bytes(8)]))
        self.assertTrue(out["frames"][0]["ok"])
        self.assertEqual(out["frames"][0]["crc32"], "%08x" % zlib.crc32(bytes(12)))

    def test_bad_width(self):
        with self.assertRaises(VixlError):
            parse(pack(6, 2, []))


if __name__ == "__main__":
    unittest.main()
