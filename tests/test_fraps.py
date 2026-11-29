import struct
import unittest

from frapskit.fraps import FrapsError, parse


class BasicTests(unittest.TestCase):
    def test_bad_magic(self):
        with self.assertRaises(FrapsError):
            parse(b"NOTFRAP!" + bytes(16))

    def test_v1_solid_bgr24(self):
        # 2x2 solid BGR24 -> identical whether flipped or not
        pkt = struct.pack("<I", 1) + bytes([0x44] * 12)
        data = b"FRAPS000" + struct.pack("<HHH", 2, 2, 1) + struct.pack("<I", len(pkt)) + pkt
        out = parse(data)
        self.assertTrue(out["frames"][0]["ok"])


if __name__ == "__main__":
    unittest.main()
