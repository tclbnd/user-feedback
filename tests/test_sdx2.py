import struct
import unittest
from pathlib import Path

from sdx2kit.sdx2 import Sdx2Error, parse


def build(channels=1, flags=0, rate=22050, packets=(), trailer=b""):
    hdr = b"SDX2AUD0" + struct.pack("<HHII", channels, flags, rate, len(packets))
    body = b"".join(struct.pack("<I", len(p)) + p for p in packets)
    return hdr + body + trailer


class TestSdx2(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.sdx2"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(Sdx2Error):
            parse(b"WRONGSIG" + b"\x00" * 16)

    def test_square_delta_byte_decoding(self):
        # delta = (byte >> 1) ** 2, added when bit0 set, subtracted otherwise
        pkt = bytes([0x10, 0x05, 0x09, 0xF0, 0xF3, 0x00, 0x15, 0xE7,
                     0x20, 0x11, 0x82, 0x0F, 0x40, 0xDF, 0x01, 0xFE])
        res = parse(build(channels=1, packets=[pkt]))
        self.assertEqual(res["samples"], 16)
        self.assertEqual(res["first_samples"],
                         [-64, -60, -44, -14444, 197, 197, 297, 13522])

    def test_stereo_bytes_are_interleaved(self):
        # L0 R0 L1 R1: left accumulates +1 twice, right -1 twice
        res = parse(build(channels=2, packets=[bytes([0x03, 0x02, 0x03, 0x02])]))
        self.assertEqual(res["samples"], 2)
        self.assertEqual(res["first_samples"], [1, -1, 2, -2])

    def test_state_carries_across_packets(self):
        pkt = bytes([0x03, 0x05, 0x07, 0x02])
        one = parse(build(channels=1, packets=[pkt]))
        two = parse(build(channels=1, packets=[pkt[:2], pkt[2:]]))
        self.assertEqual(one["crc32"], two["crc32"])
        self.assertEqual(two["first_samples"], [1, 5, 14, 13])

    def test_saturation_clamps_to_int16(self):
        res = parse(build(channels=1, packets=[bytes([0xFF] * 4)]))
        self.assertEqual(res["first_samples"], [16129, 32258, 32767, 32767])
        res = parse(build(channels=1, packets=[bytes([0xFE] * 4)]))
        self.assertEqual(res["first_samples"], [-16129, -32258, -32768, -32768])

    def test_reject_odd_sized_stereo_packet(self):
        with self.assertRaises(Sdx2Error):
            parse(build(channels=2, packets=[b"\x01\x02\x03"]))

    def test_reject_nonzero_flags(self):
        with self.assertRaises(Sdx2Error):
            parse(build(flags=1, packets=[b"\x00"]))

    def test_reject_trailing_bytes(self):
        with self.assertRaises(Sdx2Error):
            parse(build(packets=[b"\x00"], trailer=b"\x00"))

    def test_reject_truncated_packet(self):
        data = build(packets=[b"\x01\x02"])
        with self.assertRaises(Sdx2Error):
            parse(data[:-1])


if __name__ == "__main__":
    unittest.main()
