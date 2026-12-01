import struct
import unittest
import zlib
from pathlib import Path

from dk4kit.dk4 import Dk4Error, parse

EX_DIR = Path(__file__).resolve().parent.parent / "examples"


def ch_header(predictor: int, step_index: int) -> bytes:
    """Build one 4-byte DK4 per-channel header (i16 predictor, i16 index)."""
    return struct.pack("<hh", predictor, step_index)


def build_dk4(blocks, sample_rate=22050, channels=1, flags=0,
              block_align=0, block_count=None):
    """Frame raw DK4 blocks inside the DK4AUDIO container."""
    body = b"".join(struct.pack("<I", len(block)) + block for block in blocks)
    if block_count is None:
        block_count = len(blocks)
    header = b"DK4AUDIO" + struct.pack(
        "<HBBHH", sample_rate, channels, flags, block_align, block_count
    )
    return header + body


def crc_of_samples(samples):
    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    return f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}"


class TestExampleFixtures(unittest.TestCase):
    def test_examples_parse(self):
        files = sorted(EX_DIR.glob("*.dk4"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_mono_example_golden(self):
        res = parse((EX_DIR / "dk4_mono.dk4").read_bytes())
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["sample_rate"], 22050)
        self.assertEqual(res["block_align"], 0)
        self.assertEqual(res["blocks"], 1)
        # 1 header predictor + 12 payload bytes * 2 nibbles.
        self.assertEqual(res["samples"], 25)
        self.assertEqual(res["duration"], 0.001134)
        self.assertEqual(res["peak"], 1604)
        self.assertEqual(
            res["first_samples"],
            [1200, 1182, 1192, 1164, 1189, 1144, 1212, 1221],
        )
        self.assertEqual(res["crc32"], "81d309e1")

    def test_stereo_example_golden(self):
        res = parse((EX_DIR / "dk4_stereo.dk4").read_bytes())
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["sample_rate"], 44100)
        # 1 header frame + 11 payload bytes, one nibble per channel per byte.
        self.assertEqual(res["samples"], 12)
        self.assertEqual(res["duration"], 0.000272)
        self.assertEqual(res["peak"], 900)
        # Header predictors first ([L0, R0]), then low nibble -> L, high -> R.
        self.assertEqual(
            res["first_samples"],
            [500, -900, 493, -861, 481, -801, 466, -724],
        )
        self.assertEqual(res["crc32"], "43c1e067")


class TestBlockStartAndBoundaries(unittest.TestCase):
    def test_header_predictor_is_emitted_as_first_sample(self):
        # idx=0/step=7 makes every zero nibble leave the predictor unchanged;
        # only the anchor sample accounts for the extra output frame.
        block = ch_header(1234, 0) + b"\x00\x00"
        res = parse(build_dk4([block]))
        self.assertEqual(res["samples"], 5)  # anchor + 2 bytes * 2 nibbles
        self.assertEqual(res["first_samples"], [1234] * 5)
        self.assertEqual(res["crc32"], crc_of_samples([1234] * 5))

    def test_mono_nibble_order_low_first(self):
        # Header pred 0/idx 0; byte 0x01 packs nibble 1 (low) then 0 (high).
        # n=1 raises 0 -> 1; the following n=0 keeps the state at 1.
        block = ch_header(0, 0) + b"\x01"
        res = parse(build_dk4([block]))
        self.assertEqual(res["samples"], 3)  # anchor + 2 nibbles
        self.assertEqual(res["first_samples"], [0, 1, 1])

    def test_multi_block_keeps_each_anchor_and_no_lost_frames(self):
        block_a = ch_header(100, 0) + b"\x00\x00"   # 5 samples of 100
        block_b = ch_header(-200, 0) + b"\x00"      # 3 samples of -200
        expected = [100] * 5 + [-200] * 3
        res = parse(build_dk4([block_a, block_b]))
        self.assertEqual(res["blocks"], 2)
        self.assertEqual(res["samples"], 8)
        self.assertEqual(
            res["first_samples"],
            [100, 100, 100, 100, 100, -200, -200, -200],
        )
        self.assertEqual(res["crc32"], crc_of_samples(expected))

    def test_block_state_resets_from_each_header(self):
        # Block A starts at idx 88: two zero nibbles decode +4095 then +3724
        # (pred 0 -> 4095 -> 7819, index 88 -> 87 -> 86).
        block_a = ch_header(0, 88) + b"\x00"       # [anchor 0, 4095, 7819]
        # Block B re-initialises to idx 0 instead of carrying idx 86: its
        # 0x01 byte then decodes [1, 1] as in the low-nibble-order test.
        block_b = ch_header(0, 0) + b"\x01"        # [anchor 0, 1, 1]
        res = parse(build_dk4([block_a, block_b]))
        self.assertEqual(res["samples"], 6)
        self.assertEqual(
            res["first_samples"], [0, 4095, 7819, 0, 1, 1]
        )

    def test_stereo_block_boundary_interleaving(self):
        block_a = ch_header(100, 0) + ch_header(200, 0) + b"\x00"
        block_b = ch_header(-50, 0) + ch_header(-60, 0) + b"\x00\x00"
        expected = [100, 200, 100, 200] + [-50, -60] * 3
        res = parse(build_dk4([block_a, block_b], channels=2))
        self.assertEqual(res["samples"], 5)  # per channel
        self.assertEqual(
            res["first_samples"],
            [100, 200, 100, 200, -50, -60, -50, -60],
        )
        self.assertEqual(res["crc32"], crc_of_samples(expected))


class TestStereoLayout(unittest.TestCase):
    def test_nibbles_split_across_channels_within_byte(self):
        # One odd-length payload byte (0x10): low nibble 0 -> L, high nibble 1
        # -> R.  The odd tail must not be dropped.
        block = ch_header(0, 0) + ch_header(0, 0) + b"\x10"
        res = parse(build_dk4([block], channels=2))
        self.assertEqual(res["samples"], 2)  # anchor frame + 1 data frame
        self.assertEqual(res["first_samples"], [0, 0, 0, 1])

    def test_low_nibble_is_left_high_is_right(self):
        # 0x21: low nibble 1 drives L (100 -> 101), high nibble 2 drives R
        # (-100 + (7>>1) = -97).
        block = ch_header(100, 0) + ch_header(-100, 0) + b"\x21"
        res = parse(build_dk4([block], channels=2))
        self.assertEqual(res["first_samples"], [100, -100, 101, -97])

    def test_stereo_zero_payload_keeps_channels_separate(self):
        block = ch_header(100, 0) + ch_header(-100, 0) + b"\x00\x00\x00"
        res = parse(build_dk4([block], channels=2))
        self.assertEqual(res["samples"], 4)
        self.assertEqual(
            res["first_samples"],
            [100, -100, 100, -100, 100, -100, 100, -100],
        )


class TestBlockAlignCap(unittest.TestCase):
    def _mono_block(self, payload_len):
        return ch_header(100, 0) + b"\x00" * payload_len

    def test_block_align_caps_decoded_bytes(self):
        block = self._mono_block(4)  # 8 bytes total
        res = parse(build_dk4([block], block_align=6))
        # Only the 4-byte header + 2 of the 4 payload bytes are decoded.
        self.assertEqual(res["samples"], 5)
        self.assertEqual(res["first_samples"], [100] * 5)

    def test_block_align_equal_header_decodes_anchor_only(self):
        block = self._mono_block(4)
        res = parse(build_dk4([block], block_align=4))
        self.assertEqual(res["samples"], 1)
        self.assertEqual(res["first_samples"], [100])

    def test_block_align_larger_than_packet_uses_full_packet(self):
        block = self._mono_block(4)
        res = parse(build_dk4([block], block_align=64))
        self.assertEqual(res["samples"], 9)  # anchor + 4*2 nibbles

    def test_cap_does_not_desync_block_framing(self):
        first = self._mono_block(4)           # pkt_size 8, capped at 6
        second = ch_header(-7, 0) + b"\x00"   # 5 bytes, fully decoded
        res = parse(build_dk4([first, second], block_align=6))
        self.assertEqual(res["blocks"], 2)
        # First block: 5 x 100.  Second block: anchor -7 + 2 zero nibbles.
        self.assertEqual(res["first_samples"], [100] * 5 + [-7, -7, -7])
        self.assertEqual(res["samples"], 8)

    def test_invalid_block_align_rejected(self):
        with self.assertRaises(Dk4Error):
            parse(build_dk4([self._mono_block(1)], block_align=3))
        stereo_block = ch_header(1, 0) + ch_header(2, 0) + b"\x00"
        with self.assertRaises(Dk4Error):
            parse(build_dk4([stereo_block], channels=2, block_align=7))
        # block_align == 4*channels is the minimum legal value.
        res = parse(build_dk4([self._mono_block(0)], block_align=4))
        self.assertEqual(res["samples"], 1)


class TestInputBoundaryValidation(unittest.TestCase):
    def test_reject_bad_magic(self):
        with self.assertRaises(Dk4Error):
            parse(b"BADMAGIC" + b"\x00" * 16)

    def test_reject_short_or_non_bytes_input(self):
        with self.assertRaises(Dk4Error):
            parse(b"DK4AUDIO")
        with self.assertRaises(Dk4Error):
            parse(b"")
        with self.assertRaises(Dk4Error):
            parse("DK4AUDIO" + "\x00" * 8)

    def test_reject_zero_sample_rate(self):
        with self.assertRaises(Dk4Error):
            parse(build_dk4([], sample_rate=0))

    def test_reject_unsupported_channel_count(self):
        with self.assertRaises(Dk4Error):
            parse(build_dk4([], channels=3))
        with self.assertRaises(Dk4Error):
            parse(build_dk4([], channels=0))

    def test_reject_nonzero_flags(self):
        with self.assertRaises(Dk4Error):
            parse(build_dk4([], flags=1))

    def test_reject_out_of_range_step_index(self):
        with self.assertRaises(Dk4Error):
            parse(build_dk4([ch_header(0, 89)]))
        with self.assertRaises(Dk4Error):
            parse(build_dk4([ch_header(0, -1)]))
        # Raw u8 index byte 200 with zero high byte must be rejected too.
        bad = struct.pack("<h", 0) + bytes([200, 0])
        with self.assertRaises(Dk4Error):
            parse(build_dk4([bad]))

    def test_reject_block_shorter_than_channel_headers(self):
        with self.assertRaises(Dk4Error):
            parse(build_dk4([b"\x00\x00"]))
        with self.assertRaises(Dk4Error):
            parse(build_dk4([b"\x00" * 6], channels=2))

    def test_reject_truncated_block_length(self):
        header = b"DK4AUDIO" + struct.pack("<HBBHH", 22050, 1, 0, 0, 1)
        with self.assertRaises(Dk4Error):
            parse(header)

    def test_reject_truncated_block_payload(self):
        data = b"DK4AUDIO" + struct.pack("<HBBHH", 22050, 1, 0, 0, 1)
        data += struct.pack("<I", 16) + b"\x01\x02\x03"  # claims 16, gives 3
        with self.assertRaises(Dk4Error):
            parse(data)

    def test_reject_trailing_bytes(self):
        good = build_dk4([ch_header(0, 0) + b"\x00"])
        with self.assertRaises(Dk4Error):
            parse(good + b"\x00")

    def test_reject_block_count_beyond_available_blocks(self):
        one_block = build_dk4([ch_header(0, 0)])
        # Rewrite the 8 header field bytes in place to declare two blocks
        # while only one block is framed.
        data = (
            one_block[:8]
            + struct.pack("<HBBHH", 22050, 1, 0, 0, 2)
            + one_block[16:]
        )
        with self.assertRaises(Dk4Error):
            parse(data)

    def test_empty_block_count_is_valid_silence(self):
        res = parse(build_dk4([], block_count=0))
        self.assertEqual(res["blocks"], 0)
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["duration"], 0.0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["crc32"], "00000000")


if __name__ == "__main__":
    unittest.main()
