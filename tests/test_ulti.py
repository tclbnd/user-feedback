import struct
import unittest
import zlib

from ultikit.ulti import UltiError, parse


def pack(w, h, pkts):
    return (b"ULTISEQ0" + struct.pack("<HHH", w, h, len(pkts))
            + b"".join(struct.pack("<I", len(p)) + p for p in pkts))


class BasicTests(unittest.TestCase):
    def test_eof_empty_frame(self):
        out = parse(pack(8, 8, [bytes([0x73])]))
        self.assertTrue(out["frames"][0]["ok"])
        self.assertEqual(out["frames"][0]["crc32"], "%08x" % zlib.crc32(bytes(64 + 4 + 4)))

    def test_bad_magic(self):
        with self.assertRaises(UltiError):
            parse(b"NOTULTI!" + bytes(16))


if __name__ == "__main__":
    unittest.main()
