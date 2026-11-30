import struct
import unittest

from dfpwmkit.dfpwm import DfpwmError, parse


def pack(rate, ch, pkts):
    return (b"DFPWM001" + struct.pack("<HBBI", rate, ch, 0, len(pkts))
            + b"".join(struct.pack("<I", len(p)) + p for p in pkts))


class BasicTests(unittest.TestCase):
    def test_zero_packets(self):
        out = parse(pack(48000, 1, []))
        self.assertEqual(out["bytes"], 0)
        self.assertEqual(out["samples_per_channel"], 0)

    def test_bad_magic(self):
        with self.assertRaises(DfpwmError):
            parse(b"NOTDFPWM" + bytes(16))


if __name__ == "__main__":
    unittest.main()
