import struct
import unittest
import zlib
from pathlib import Path

from radadpcmkit.radadpcm import RadAdpcmError, parse

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def make_rad(blocks, channels, sample_rate=22050, block_align=None, reserved=0,
             block_count=None, magic=b"RADADPCM", trailing=b""):
    if block_align is None:
        block_align = len(blocks[0]) if blocks else 4 * channels
    if block_count is None:
        block_count = len(blocks)
    header = magic + struct.pack(
        "<HBBHH", sample_rate, channels, reserved, block_align, block_count
    )
    return header + b"".join(blocks) + trailing


def make_block(channels, step_indices, predictors, body):
    header = b"".join(
        struct.pack("<Hh", step_indices[ch], predictors[ch]) for ch in range(channels)
    )
    return header + bytes(body)


class TestRadAdpcm(unittest.TestCase):
    def test_examples_parse(self):
        files = sorted(EXAMPLES.glob("*.rad"))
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

    def test_example_values_match_reference(self):
        """Values below come from FFmpeg's ADPCM_IMA_RAD decoder."""
        mono = parse((EXAMPLES / "rad_mono.rad").read_bytes())
        self.assertEqual(mono["channels"], 1)
        self.assertEqual(mono["block_align"], 32)
        self.assertEqual(mono["blocks"], 1)
        self.assertEqual(mono["samples"], 56)
        self.assertEqual(mono["first_samples"], [1194, 1246, 1212, 1280, 1416, 1710, 2089, 1936])
        self.assertEqual(mono["peak"], 32768)
        self.assertEqual(mono["crc32"], "30438dee")

        stereo = parse((EXAMPLES / "rad_stereo.rad").read_bytes())
        self.assertEqual(stereo["channels"], 2)
        self.assertEqual(stereo["block_align"], 40)
        self.assertEqual(stereo["blocks"], 2)
        self.assertEqual(stereo["samples"], 64)
        self.assertEqual(stereo["first_samples"], [958, -1241, 901, -1403, 923, -1684, 820, -1646])
        self.assertEqual(stereo["peak"], 32768)
        self.assertEqual(stereo["crc32"], "ab1be41d")

    def test_block_header_is_step_first(self):
        """FFmpeg reads (u16 step_index, s16 predictor); the reverse order fails."""
        block = make_block(1, [18], [1250], [0x00, 0x00, 0x00, 0x00])
        res = parse(make_rad([block], 1, block_align=8))
        self.assertEqual(res["samples"], 8)
        # A predictor-sized value in the step slot would be rejected as a bad index.
        bad = make_block(1, [1250], [18], [0x00] * 4)
        with self.assertRaises(RadAdpcmError):
            parse(make_rad([bad], 1, block_align=8))

    def test_low_nibble_decoded_first(self):
        quiet = make_block(1, [20], [0], bytes(4))
        loud_low = make_block(1, [20], [0], [0x07, 0x00, 0x00, 0x00])
        quiet_samples = parse(make_rad([quiet], 1, block_align=8))["first_samples"]
        low_samples = parse(make_rad([loud_low], 1, block_align=8))["first_samples"]
        self.assertGreater(low_samples[0], quiet_samples[0])
        loud_high = make_block(1, [20], [0], [0x70, 0x00, 0x00, 0x00])
        high_samples = parse(make_rad([loud_high], 1, block_align=8))["first_samples"]
        self.assertEqual(high_samples[0], quiet_samples[0])
        self.assertGreater(high_samples[1], quiet_samples[1])

    def test_stereo_bytes_interleave_per_channel(self):
        """Byte i of a stereo block feeds channel i % 2, four bytes per group."""
        channels = 2
        body_len = 8
        block_align = 4 * channels + body_len
        quiet = make_block(channels, [20, 20], [0, 0], bytes(body_len))
        base = parse(make_rad([quiet], channels, block_align=block_align))
        for i in range(body_len):
            body = bytearray(body_len)
            body[i] = 0x07
            block = make_block(channels, [20, 20], [0, 0], body)
            res = parse(make_rad([block], channels, block_align=block_align))
            # Every body byte must influence the output somewhere.
            self.assertNotEqual(res["crc32"], base["crc32"], "byte %d had no effect" % i)
            # The first body byte of each channel lands in the first frames.
            if i < channels:
                changed = [
                    k for k in range(len(res["first_samples"]))
                    if res["first_samples"][k] != base["first_samples"][k]
                ]
                self.assertTrue(changed, "byte %d had no early effect" % i)
                self.assertEqual(changed[0] % channels, i % channels)

    def test_multiple_blocks_concatenate(self):
        block = make_block(1, [20], [100], [0x12, 0x34, 0x56, 0x78])
        one = parse(make_rad([block], 1, block_align=8))
        two = parse(make_rad([block, block], 1, block_align=8))
        self.assertEqual(two["blocks"], 2)
        self.assertEqual(two["samples"], 2 * one["samples"])
        self.assertEqual(two["first_samples"], one["first_samples"])
        # Each block restarts from its own header predictor.
        pcm_one = struct.pack("<%dh" % one["samples"], *one["first_samples"])
        self.assertNotEqual(one["crc32"], "")
        self.assertEqual(two["duration"], round(2 * one["samples"] / 22050, 6))
        self.assertEqual(len(pcm_one), 2 * one["samples"])

    def test_reject_invalid_step_index(self):
        block = make_block(1, [89], [0], [0x00] * 4)
        with self.assertRaises(RadAdpcmError):
            parse(make_rad([block], 1, block_align=8))
        block = make_block(2, [20, 200], [0, 0], [0x00] * 8)
        with self.assertRaises(RadAdpcmError):
            parse(make_rad([block], 2, block_align=16))

    def test_reject_truncated_and_trailing(self):
        block = make_block(1, [20], [0], [0x00] * 4)
        data = make_rad([block], 1, block_align=8)
        with self.assertRaises(RadAdpcmError):
            parse(data[:-1])
        with self.assertRaises(RadAdpcmError):
            parse(data + b"\x00")

    def test_reject_header_errors(self):
        block = make_block(1, [20], [0], [0x00] * 4)
        cases = [
            make_rad([block], 1, sample_rate=0, block_align=8),
            make_rad([block], 3, block_align=8),
            make_rad([block], 1, reserved=1, block_align=8),
            make_rad([block], 1, block_align=4),
        ]
        for data in cases:
            with self.assertRaises(RadAdpcmError):
                parse(data)

    def test_reject_unaligned_block_body(self):
        # Stereo block_align must keep (block_align - 8) divisible by 2.
        block = make_block(2, [20, 20], [0, 0], [0x00] * 5)
        with self.assertRaises(RadAdpcmError):
            parse(make_rad([block], 2, block_align=13))

    def test_empty_stream(self):
        res = parse(make_rad([], 1, block_align=8, block_count=0))
        self.assertEqual(res["blocks"], 0)
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["duration"], 0.0)
        self.assertEqual(res["crc32"], "%08x" % (zlib.crc32(b"") & 0xFFFFFFFF))

    def test_reject_non_bytes(self):
        with self.assertRaises(RadAdpcmError):
            parse("not bytes")


if __name__ == "__main__":
    unittest.main()
