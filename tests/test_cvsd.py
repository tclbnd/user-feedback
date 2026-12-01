import struct
import unittest
from pathlib import Path

from cvsdkit.cvsd import (
    DELTA_LIMIT,
    DELTA_MIN,
    CvsdError,
    _ChannelState,
    parse,
)


def header(sample_rate=8000, channels=1, flags=0, packet_count=1):
    return b"CVSD0000" + struct.pack("<HBBI", sample_rate, channels, flags, packet_count)


def packet(payload):
    return struct.pack("<I", len(payload)) + payload


def reverse_bits(byte_val):
    return int(f"{byte_val:08b}"[::-1], 2)


class TestCvsd(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.cvsd"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertIn(res["bit_order"], ("lsb", "msb"))
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(CvsdError):
            parse(b"BADMAGIC" + b"\x00" * 16)

    def test_reject_header_and_packet_violations(self):
        # Non-zero reserved flag bits must be rejected (every upper bit).
        for bad_flags in (0x02, 0x80, 0xFE, 0xFF):
            with self.subTest(flags=bad_flags):
                with self.assertRaises(CvsdError):
                    parse(header(flags=bad_flags) + packet(b"\x00"))
        # Odd-sized stereo packet.
        with self.assertRaises(CvsdError):
            parse(header(channels=2) + packet(b"\x00\x00\x01"))
        # Trailing bytes after the last declared packet.
        with self.assertRaises(CvsdError):
            parse(header() + packet(b"\x00") + b"X")
        # Truncated packet header / payload.
        with self.assertRaises(CvsdError):
            parse(header() + b"\x02\x00")
        with self.assertRaises(CvsdError):
            parse(header() + struct.pack("<I", 5) + b"\x01\x02")
        # Zero sample rate and unsupported channel counts.
        with self.assertRaises(CvsdError):
            parse(header(sample_rate=0) + packet(b""))
        with self.assertRaises(CvsdError):
            parse(header(channels=3) + packet(b""))

    def test_msb_and_lsb_bit_order(self):
        payload = bytes([0x01, 0xA5, 0x7C, 0xF0])
        reversed_payload = bytes(reverse_bits(b) for b in payload)
        lsb = parse(header(flags=0) + packet(payload))
        msb = parse(header(flags=1) + packet(reversed_payload))
        self.assertEqual(lsb["bit_order"], "lsb")
        self.assertEqual(msb["bit_order"], "msb")
        # Bit-reversed streams must decode identically across the two orders.
        self.assertEqual(lsb["crc32"], msb["crc32"])
        self.assertEqual(lsb["first_samples"], msb["first_samples"])
        # Same byte, different order: first extracted bit differs in sign.
        self.assertLess(parse(header(flags=0) + packet(b"\x01"))["first_samples"][0], 0)
        self.assertGreater(parse(header(flags=1) + packet(b"\x01"))["first_samples"][0], 0)

    def test_stereo_channel_isolation(self):
        mono = parse(header(channels=1) + packet(b"\xff\x00\xf0"))
        stereo = parse(header(channels=2) + packet(b"\xff\xaa\x00\x55\xf0\x0f"))
        # Left channel bytes decode exactly like the standalone mono stream
        # (first_samples holds only the first 8 interleaved frames).
        left = stereo["first_samples"][0::2]
        self.assertEqual(left, mono["first_samples"][: len(left)])
        # Right channel must not track the left one (no shared state).
        self.assertNotEqual(
            stereo["first_samples"][1::2], stereo["first_samples"][0::2]
        )
        # Each stereo byte yields 8 samples per channel.
        self.assertEqual(
            parse(header(channels=2) + packet(b"\xff\xaa\x00\x55"))["samples"], 16
        )

    def test_state_persists_across_packages_including_empty(self):
        split = parse(header(channels=2, packet_count=2) + packet(b"\xff\x00") + packet(b"\xf0\x0f"))
        whole = parse(header(channels=2, packet_count=1) + packet(b"\xff\x00\xf0\x0f"))
        self.assertEqual(split["crc32"], whole["crc32"])
        # An empty packet adds no samples but must not reset decoder state.
        with_empty = parse(
            header(channels=2, packet_count=3)
            + packet(b"\xff\x00") + packet(b"") + packet(b"\xf0\x0f")
        )
        self.assertEqual(with_empty["crc32"], whole["crc32"])
        self.assertEqual(with_empty["samples"], whole["samples"])

    def test_run_length_detector_uses_four_bits(self):
        st = _ChannelState()
        for _ in range(3):
            st.step_bit(0)
        # Three equal bits must not expand the step size under J = 4.
        self.assertLessEqual(st.delta, DELTA_MIN)
        st.step_bit(0)
        self.assertEqual(st.delta, DELTA_MIN * 2)
        # Same rule for four consecutive ones.
        st = _ChannelState()
        for _ in range(4):
            st.step_bit(1)
        self.assertEqual(st.delta, DELTA_MIN * 2)

    def test_step_size_clamps(self):
        # Decay never drops below DELTA_MIN even for a long alternating run.
        st = _ChannelState()
        for i in range(500):
            st.step_bit(i & 1)
        self.assertEqual(st.delta, DELTA_MIN)
        # Expansion never exceeds DELTA_LIMIT.
        st = _ChannelState()
        for _ in range(30):
            st.step_bit(0)
        self.assertEqual(st.delta, DELTA_LIMIT)

    def test_output_saturates_inside_signed_16bit(self):
        res = parse(
            header(packet_count=2) + packet(b"\xff" * 40) + packet(b"\x00" * 40)
        )
        self.assertLessEqual(res["peak"], 32768)
        self.assertGreater(res["samples"], 0)

    def test_empty_stream(self):
        res = parse(header(packet_count=0))
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["duration"], 0.0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["crc32"], "00000000")


if __name__ == "__main__":
    unittest.main()
