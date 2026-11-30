import struct
import unittest

from xbinkit.xbin import XbinError, parse


class BasicTests(unittest.TestCase):
    def test_raw_2x1_cell(self):
        data = b"XBIN" + struct.pack("<HHBB", 2, 1, 8, 0) + bytes([0x41, 0x1F, 0x42, 0x2E])
        out = parse(data)
        self.assertEqual((out["width"], out["height"]), (16, 8))
        self.assertFalse(out["compressed"])

    def test_bad_magic(self):
        with self.assertRaises(XbinError):
            parse(b"NOTXB" + bytes(16))


if __name__ == "__main__":
    unittest.main()
