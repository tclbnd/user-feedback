import struct
import unittest
import zlib

from qpegkit.qpeg import QpegError, parse


def pack(w, h, pkts, pal=None):
    p = pal if pal is not None else bytes(768)
    return (b"QPEGSEQ0" + struct.pack("<HHH", w, h, len(pkts)) + p
            + b"".join(struct.pack("<I", len(k)) + k for k in pkts))


class BasicTests(unittest.TestCase):
    def test_short_copy_intra(self):
        pal = bytes([0, 0, 0, 10, 20, 30] + [0] * (768 - 6))
        pkt = bytes(4) + bytes(128) + bytes([0, 0x10, 3, 1, 1, 1, 1, 0xFC])
        out = parse(pack(2, 2, [pkt], pal))
        self.assertTrue(out["frames"][0]["ok"])
        self.assertEqual(out["frames"][0]["crc32"], "%08x" % zlib.crc32(bytes([10, 20, 30]) * 4))

    def test_bad_magic(self):
        with self.assertRaises(QpegError):
            parse(b"NOTQPEG!" + bytes(800))


if __name__ == "__main__":
    unittest.main()
