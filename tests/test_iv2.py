import struct
import unittest

from iv2kit.iv2 import Iv2Error, parse


class BasicTests(unittest.TestCase):
    def test_short_packet_rejected_per_frame(self):
        data = b"IR2VID00" + struct.pack("<HHH", 8, 8, 1) + struct.pack("<I", 20) + bytes(20)
        out = parse(data)
        self.assertFalse(out["frames"][0]["ok"])

    def test_bad_magic(self):
        with self.assertRaises(Iv2Error):
            parse(b"NOTIV2!!" + bytes(16))


if __name__ == "__main__":
    unittest.main()
