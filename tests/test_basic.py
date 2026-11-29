import struct
import unittest

from macekit.mace import MaceError, parse


def pack(rate, channels, ratio, packets):
    return (b"MACEAUD0"
            + struct.pack("<HBBI", rate, channels, ratio, len(packets))
            + b"".join(struct.pack("<I", len(p)) + p for p in packets))


class BasicTests(unittest.TestCase):
    def test_mace3_mono_count(self):
        out = parse(pack(22254, 1, 3, [bytes([0x00, 0x00])]))
        self.assertEqual(out["samples"], 6)
        self.assertEqual(out["ratio"], 3)

    def test_bad_magic(self):
        with self.assertRaises(MaceError):
            parse(b"NOTMACE!" + bytes(12))


if __name__ == "__main__":
    unittest.main()
