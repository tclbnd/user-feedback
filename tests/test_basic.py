import struct
import unittest
import zlib

from vcrkit.vcr import VcrError, parse


def pack(w, h, pkts):
    return (b"VCR1SEQ0" + struct.pack("<HHH", w, h, len(pkts))
            + b"".join(struct.pack("<I", len(p)) + p for p in pkts))


class BasicTests(unittest.TestCase):
    def test_zero_frame(self):
        # 8x4 frame needs 32 + 4 + 20 = 56 bytes
        out = parse(pack(8, 4, [bytes(56)]))
        self.assertTrue(out["frames"][0]["ok"])
        self.assertEqual(out["frames"][0]["crc32"], "%08x" % zlib.crc32(bytes(36)))

    def test_bad_dims(self):
        with self.assertRaises(VcrError):
            parse(pack(12, 4, []))


if __name__ == "__main__":
    unittest.main()
