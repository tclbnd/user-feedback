import struct
import unittest
import zlib

from bpskit.bps import BpsError, parse


def pack(w, h, bpp, payload):
    return b"8BPSIMG0" + struct.pack("<HHB", w, h, bpp) + payload


class BasicTests(unittest.TestCase):
    def test_8bpp_single_row(self):
        # 4x1 8bpp: line len=5, literal count=4 (code=3) + 4 bytes
        payload = struct.pack(">H", 5) + bytes([3, 10, 20, 30, 40])
        out = parse(pack(4, 1, 8, payload))
        self.assertEqual(out["picture_crc32"], "%08x" % zlib.crc32(bytes([10, 20, 30, 40])))

    def test_bad_magic(self):
        with self.assertRaises(BpsError):
            parse(b"NOT8BPS!" + bytes(16))


if __name__ == "__main__":
    unittest.main()
