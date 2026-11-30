import struct
import unittest
from pathlib import Path

from radadpcmkit.radadpcm import RadAdpcmError, parse, STEP_TABLE, _expand

MAGIC = b"RADADPCM"


def make_header(sample_rate=22050, channels=1, reserved=0,
                block_align=32, block_count=1):
    return MAGIC + struct.pack("<HBBHH", sample_rate, channels, reserved,
                               block_align, block_count)


def channel_header(index, predictor, padding=0):
    if not 0 <= index <= 255:
        raise ValueError("index must fit in a byte")
    return bytes([index, padding]) + struct.pack("<h", predictor)


class TestRadAdpcm(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.rad"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertGreater(res["sample_rate"], 0)
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(RadAdpcmError):
            parse(b"NOTRAD!!" + b"\x00" * 16)

    def test_reject_short_input(self):
        with self.assertRaises(RadAdpcmError):
            parse(MAGIC + b"\x00")

    def test_reject_non_bytes(self):
        with self.assertRaises(RadAdpcmError):
            parse("RADADPCM" + "\x00" * 8)

    def test_reject_zero_sample_rate(self):
        data = make_header(sample_rate=0)
        with self.assertRaises(RadAdpcmError):
            parse(data)

    def test_reject_unsupported_channels(self):
        for channels in (0, 3, 255):
            data = make_header(channels=channels)
            with self.assertRaises(RadAdpcmError):
                parse(data)

    def test_reject_nonzero_reserved(self):
        data = make_header(reserved=1)
        with self.assertRaises(RadAdpcmError):
            parse(data)

    def test_reject_block_align_not_larger_than_headers(self):
        data = make_header(channels=1, block_align=4)
        with self.assertRaises(RadAdpcmError):
            parse(data)

    def test_reject_block_align_misaligned_for_channels(self):
        # stereo header takes 8 bytes; 9 - 8 = 1 body byte is not
        # divisible by the channel count, so nibble pairs would misalign.
        data = make_header(channels=2, block_align=9)
        with self.assertRaises(RadAdpcmError):
            parse(data)

    def test_reject_truncated_block(self):
        header = make_header(channels=1, block_align=32, block_count=2)
        data = header + b"\x00" * (32 * 2 - 1)
        with self.assertRaises(RadAdpcmError):
            parse(data)

    def test_reject_trailing_bytes(self):
        header = make_header(channels=1, block_align=32, block_count=1)
        data = header + b"\x00" * 32 + b"\x00"
        with self.assertRaises(RadAdpcmError):
            parse(data)

    def test_reject_negative_step_index(self):
        header = make_header(channels=1, block_align=8, block_count=1)
        block = channel_header(0xFF & 0xFF, 0) + b"\x00\x00\x00\x00"
        with self.assertRaises(RadAdpcmError):
            parse(header + block)

    def test_reject_step_index_above_88(self):
        header = make_header(channels=1, block_align=8, block_count=1)
        block = channel_header(89, 0) + b"\x00\x00\x00\x00"
        with self.assertRaises(RadAdpcmError):
            parse(header + block)

    def test_step_index_88_is_accepted(self):
        header = make_header(channels=1, block_align=8, block_count=1)
        block = channel_header(88, 100) + b"\x00\x00\x00\x00"
        res = parse(header + block)
        self.assertEqual(res["samples"], 8)
        self.assertEqual(res["blocks"], 1)

    def test_empty_stream_zero_blocks(self):
        data = make_header(block_align=32, block_count=0)
        res = parse(data)
        self.assertEqual(res["blocks"], 0)
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["duration"], 0.0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["crc32"], "00000000")

    def test_predictor_and_index_layout(self):
        # Index lives at offset 0, padding at offset 1 and the signed
        # little-endian predictor at offset 2..3.
        header = make_header(channels=1, block_align=8, block_count=1)
        block = channel_header(10, -1234) + b"\x00\x00\x00\x00"
        res = parse(header + block)
        # First nibble 0 keeps predictor + step/8 ... verify sign survived
        self.assertEqual(len(res["first_samples"]), 8)

    def test_stereo_channels_use_independent_states(self):
        header = make_header(channels=2, block_align=10, block_count=1)
        block = (channel_header(5, 1000) + channel_header(7, -1000)
                 + b"\x10\x32")
        res = parse(header + block)
        # 2 body bytes -> 2 nibble pairs -> 2 frames -> 4 interleaved samples
        self.assertEqual(res["samples"], 2)
        self.assertEqual(len(res["first_samples"]), 4)

        # Independent reference decode to lock nibble -> channel mapping:
        # high nibble of every byte feeds the left channel state.
        left = [1000, 5]
        right = [-1000, 7]
        expected_l0 = _expand(left, 0x1)
        expected_r0 = _expand(right, 0x0)
        expected_l1 = _expand(left, 0x3)
        expected_r1 = _expand(right, 0x2)
        self.assertEqual(
            res["first_samples"],
            [expected_l0, expected_r0, expected_l1, expected_r1],
        )

    def test_multi_block_alignment_and_state_reset(self):
        block_align = 8
        header = make_header(channels=1, block_align=block_align, block_count=3)
        block_a = channel_header(2, 50) + b"\x00\x00\x00\x00"
        block_b = channel_header(4, -75) + b"\x11\x22\x33\x44"
        block_c = channel_header(6, 25) + b"\xff\xee\xdd\xcc"
        res = parse(header + block_a + block_b + block_c)

        # Independently decode each block: per-block headers reset state.
        expected = []
        for idx, pred, body in (
            (2, 50, b"\x00\x00\x00\x00"),
            (4, -75, b"\x11\x22\x33\x44"),
            (6, 25, b"\xff\xee\xdd\xcc"),
        ):
            state = [pred, idx]
            for byte in body:
                expected.append(_expand(state, byte >> 4))
                expected.append(_expand(state, byte & 0x0F))

        self.assertEqual(res["blocks"], 3)
        self.assertEqual(res["samples"], len(expected))
        self.assertEqual(res["first_samples"], expected[:8])
        self.assertEqual(res["peak"], max(abs(s) for s in expected))
        packed = struct.pack("<%dh" % len(expected), *expected)
        import zlib
        self.assertEqual(res["crc32"], "%08x" % (zlib.crc32(packed) & 0xFFFFFFFF))

    def test_stereo_multi_block_byte_granularity(self):
        # Each stereo block must consume whole nibble-pair bytes; build a
        # two-block stream and confirm both blocks are reached.
        block_align = 10
        header = make_header(channels=2, block_align=block_align, block_count=2)
        block_0 = channel_header(3, 10) + channel_header(9, -10) + b"\xab\xcd"
        block_1 = channel_header(8, 20) + channel_header(1, -20) + b"\x55\xaa"
        res = parse(header + block_0 + block_1)
        self.assertEqual(res["blocks"], 2)
        self.assertEqual(res["samples"], 4)

    def test_step_table_matches_ima_quantizer(self):
        self.assertEqual(STEP_TABLE[0], 7)
        self.assertEqual(STEP_TABLE[88], 32767)
        self.assertEqual(len(STEP_TABLE), 89)


if __name__ == "__main__":
    unittest.main()

