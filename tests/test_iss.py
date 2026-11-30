import struct
import unittest
from pathlib import Path

from isskit.iss import IssError, parse

SIGNATURE = "IMA_ADPCM_Sound"


def build(packet_size, payload, stereo=0, divisor=1, data_size=None, file_id="T"):
    tokens = [
        SIGNATURE,
        str(packet_size),
        file_id,
        "0",
        str(stereo),
        "0",
        str(divisor),
        "0",
        "1.000",
        str(len(payload) if data_size is None else data_size),
    ]
    return (" ".join(tokens) + " ").encode() + payload


def state(predictor, step_index, reserved=0):
    return struct.pack("<hBB", predictor, step_index & 0xFF, reserved)


class TestIss(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.iss"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertGreater(res["sample_rate"], 0)
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(IssError):
            parse(b"NOT_ISS_HEADER 64 ID 0 0 0 1 0 1.0 0 ")

    def test_divisor_sets_sample_rate(self):
        res = parse(build(8, state(0, 0) + bytes(4), divisor=2))
        self.assertEqual(res["sample_rate"], 22050)
        self.assertAlmostEqual(res["duration"], res["samples"] / 22050, places=6)

    def test_stereo_unpacks_two_channels(self):
        payload = state(100, 10) + state(-100, 10) + bytes([0x12, 0x34, 0x56, 0x78])
        res = parse(build(12, payload, stereo=1))
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["samples"], 4)
        self.assertEqual(len(res["first_samples"]), 8)
        # each byte carries one frame: low nibble -> channel 0, high -> channel 1
        self.assertEqual(res["first_samples"], [111, -93, 130, -79, 164, -57, 160, -14])

    def test_packets_reset_state(self):
        packet = state(1000, 10) + bytes([0x02, 0x13])
        res = parse(build(6, packet + packet))
        self.assertEqual(res["packets"], 2)
        self.assertEqual(res["samples"], 8)
        # the second packet restarts from its own header state
        self.assertEqual(res["first_samples"][:4], res["first_samples"][4:])

    def test_reject_bad_stereo_flag(self):
        for flag in ("2", "-1", "x"):
            with self.assertRaises(IssError):
                parse(build(8, state(0, 0) + bytes(4), stereo=flag))

    def test_reject_bad_divisor(self):
        for divisor in (0, -1, 44101):
            with self.assertRaises(IssError):
                parse(build(8, state(0, 0) + bytes(4), divisor=divisor))

    def test_reject_step_index_out_of_range(self):
        for step_index in (89, 127, 0xC8, 0xFF):
            with self.assertRaises(IssError):
                parse(build(8, state(0, step_index) + bytes(4)))

    def test_reject_stereo_step_index_out_of_range(self):
        payload = state(0, 10) + state(0, 90) + bytes(4)
        with self.assertRaises(IssError):
            parse(build(12, payload, stereo=1))

    def test_reject_payload_length_mismatch(self):
        payload = state(0, 0) + bytes(4)
        with self.assertRaises(IssError):
            parse(build(8, payload, data_size=len(payload) + 1))

    def test_reject_unaligned_payload(self):
        with self.assertRaises(IssError):
            parse(build(8, state(0, 0) + bytes(4) + b"\x00"))

    def test_reject_truncated_header(self):
        with self.assertRaises(IssError):
            parse(SIGNATURE.encode() + b" 8 ID 0 0 0")


if __name__ == "__main__":
    unittest.main()
