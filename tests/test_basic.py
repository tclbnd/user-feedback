import struct
import unittest

from mspkit.msp import MspError, parse


def make_v1(w, h, raw_rows):
    words = [0x6144, 0x4D6E, w, h, 1, 1, 0, 0, 0, 0, 0, 0]
    ck = 0
    for v in words:
        ck ^= v
    hdr = struct.pack("<13H", *(words + [ck])) + bytes(6)
    return hdr + raw_rows


class BasicTests(unittest.TestCase):
    def test_solid_v1(self):
        out = parse(make_v1(8, 2, bytes([0xFF, 0x00])))
        self.assertEqual(out["version"], 1)
        self.assertEqual(out["white"], 8)

    def test_bad_magic(self):
        with self.assertRaises(MspError):
            parse(b"BM00" + bytes(40))


if __name__ == "__main__":
    unittest.main()
