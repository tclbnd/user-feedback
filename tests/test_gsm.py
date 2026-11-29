import struct
import unittest

from gsmkit.gsm import GsmError, parse


def pack(ms, ba, rate, pkts):
    return (b"GSM0610A" + struct.pack("<BBHI", ms, ba, rate, len(pkts))
            + b"".join(struct.pack("<I", len(p)) + p for p in pkts))


class BasicTests(unittest.TestCase):
    def test_zero_packets(self):
        out = parse(pack(0, 33, 8000, []))
        self.assertEqual(out["samples"], 0)

    def test_bad_magic(self):
        with self.assertRaises(GsmError):
            parse(b"NOTGSM!!" + bytes(16))


if __name__ == "__main__":
    unittest.main()
