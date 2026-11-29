import struct
import unittest
import zlib

from wnvkit.wnv import WnvError, parse


def pack(w, h, pkts):
    return (b"WNV1SEQ0" + struct.pack("<HHH", w, h, len(pkts))
            + b"".join(struct.pack("<I", len(p)) + p for p in pkts))


class BasicTests(unittest.TestCase):
    def test_zero_deltas(self):
        # All 0 bits -> VLC symbol 0 (1 bit) for every Y/U/V sample -> all-zero YUV422P
        pkt = bytes([0, 0, 0x50, 0, 0, 0, 0, 0]) + bytes(8)
        out = parse(pack(4, 2, [pkt]))
        self.assertTrue(out["frames"][0]["ok"])
        self.assertEqual(out["frames"][0]["crc32"], "%08x" % zlib.crc32(bytes(16)))

    def test_bad_magic(self):
        with self.assertRaises(WnvError):
            parse(b"NOTWNV1!" + bytes(16))


if __name__ == "__main__":
    unittest.main()
