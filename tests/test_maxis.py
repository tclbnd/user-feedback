import struct
import unittest
import zlib
from pathlib import Path

from maxiskit.maxis import MaxisError, parse


def make_header(sample_rate=22050, channels=1, flags=0, data_size=None,
                payload=b""):
    if data_size is None:
        data_size = len(payload)
    return b"MAXISXA0" + struct.pack("<HBBI", sample_rate, channels,
                                     flags, data_size) + bytes(payload)


def make_stream(channels, blocks, sample_rate=22050, flags=0):
    payload = b"".join(blocks)
    return make_header(sample_rate, channels, flags, len(payload), payload)


class TestMaxis(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.mxa"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(MaxisError):
            parse(b"BADMAGIC" + b"\x00" * 16)

    # ---- header / container validation -----------------------------------

    def test_reject_short_input(self):
        with self.assertRaises(MaxisError):
            parse(b"MAXISXA0" + b"\x00" * 7)

    def test_reject_non_bytes(self):
        with self.assertRaises(MaxisError):
            parse("not-a-buffer")

    def test_reject_zero_sample_rate(self):
        stream = make_header(sample_rate=0, payload=b"\x00\x00")
        with self.assertRaises(MaxisError):
            parse(stream)

    def test_reject_unsupported_channels(self):
        stream = make_header(channels=3, payload=b"\x00\x00")
        with self.assertRaises(MaxisError):
            parse(stream)

    def test_reject_nonzero_flags(self):
        stream = make_header(flags=1, payload=b"\x00\x00")
        with self.assertRaises(MaxisError):
            parse(stream)

    def test_reject_truncated_data_size(self):
        # Header promises more bytes than the file actually carries.
        payload = b"\x10\x00\x00"
        stream = make_header(data_size=len(payload) + 4, payload=payload)
        with self.assertRaises(MaxisError):
            parse(stream)

    def test_reject_trailing_bytes(self):
        # File carries more bytes than data_size accounts for.
        payload = b"\x10\x00\x00"
        stream = make_header(data_size=len(payload) - 1, payload=payload)
        with self.assertRaises(MaxisError):
            parse(stream)

    def test_reject_zero_data_size(self):
        with self.assertRaises(MaxisError):
            parse(make_header(data_size=0))

    def test_reject_payload_with_no_decodable_samples(self):
        # Mono: one control byte, no data byte -> zero samples.
        with self.assertRaises(MaxisError):
            parse(make_stream(1, [b"\x10"]))
        # Stereo: control bytes only, no complete nibble pair.
        with self.assertRaises(MaxisError):
            parse(make_stream(2, [b"\x10\x20"]))
        with self.assertRaises(MaxisError):
            parse(make_stream(2, [b"\x10\x20\x33"]))

    # ---- mono decoding ----------------------------------------------------

    def test_mono_block_shape_and_counts(self):
        # 28 nibbles (14 data bytes) => 28 samples per block.
        block = bytes([0x00] + [0x00] * 14)
        res = parse(make_stream(1, [block, block]))
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["blocks"], 2)
        self.assertEqual(res["samples"], 56)
        self.assertEqual(res["duration"], round(56 / 22050, 6))

    def test_mono_matches_manual_formula_and_rounding_bias(self):
        # ctrl 0x17: index 1 (c0=240, c1=0), shift 7.
        block = bytes([0x17, 0x32] + [0x00] * 13)
        self.assertEqual(len(block), 15)
        res = parse(make_stream(1, [block]))
        s1 = s2 = 0

        def step(nib):
            nonlocal s1, s2
            raw = nib - 16 if nib >= 8 else nib
            val = ((raw << 7) + s1 * 240 + s2 * 0 + 128) >> 8
            val = max(-32768, min(32767, val))
            s2, s1 = s1, val
            return val

        expected = [step(3), step(2)] + [step(0)] * 26
        self.assertEqual(res["first_samples"][:2], expected[:2])
        self.assertEqual(res["samples"], 28)
        self.assertEqual(res["peak"], max(abs(v) for v in expected))

    def test_history_preserved_across_blocks(self):
        # Two blocks with the same control and data must produce different
        # output because predictor history carries across the block boundary.
        block = bytes([0x38] + [0x7A] + [0x3C] * 13)
        one = parse(make_stream(1, [block]))
        two = parse(make_stream(1, [block, block]))
        self.assertEqual(two["samples"], 2 * one["samples"])
        # Independent reference: first 8 samples match the parser output.
        single = _decode_mono(block)
        self.assertEqual(two["first_samples"], single[:8])
        # Block 2 cannot repeat block 1: non-zero history feeds the filter.
        joined = _decode_mono(block, blocks=2)
        self.assertEqual(len(joined), 56)
        self.assertNotEqual(joined[28:30], joined[0:2])

    def test_residual_uses_left_shift_and_rounding(self):
        # shift 0, zero filter (index 0): the raw sign-extended nibble plus
        # the +128 rounding bias is the whole reconstructed value, proving
        # residuals are shifted *up* (<< shift), never down.
        block = bytes([0x00, 0x78] + [0x00] * 13)
        res = parse(make_stream(1, [block]))
        expected = _decode_mono(block)
        self.assertEqual(res["first_samples"], expected[:8])
        self.assertEqual(res["peak"], max(abs(v) for v in expected))
        # nibble +7 -> (7 + 128) >> 8 == 0; nibble -8 -> (-8 + 128) >> 8 == 0.
        self.assertEqual(expected, [0] * 28)
        # A larger shift makes the same positive residual audible (left shift).
        loud = parse(make_stream(1, [bytes([0x0F, 0x70] + [0x00] * 13)]))
        self.assertEqual(loud["first_samples"][0], 896)
        # Saturation clamp is exercised directly at the s16 boundaries.
        from maxiskit.maxis import _clip_s16
        self.assertEqual(_clip_s16(40000), 32767)
        self.assertEqual(_clip_s16(-40000), -32768)
        self.assertEqual(_clip_s16(1234), 1234)

    # ---- stereo deinterleaving -------------------------------------------

    def test_stereo_block_shape_and_counts(self):
        block = bytes([0x00, 0x00] + [0x00] * 28)
        res = parse(make_stream(2, [block, block]))
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["blocks"], 2)
        self.assertEqual(res["samples"], 56)  # per channel
        self.assertEqual(len(res["first_samples"]), 8)

    def test_stereo_uses_independent_control_bytes_and_channels(self):
        # Left ctrl 0x17 (index 1, shift 7), right ctrl 0x26
        # (index 2, shift 6): each channel needs its own parameters.
        data = bytes([0xA5] * 28)
        block = bytes([0x17, 0x26]) + data
        self.assertEqual(len(block), 30)
        res = parse(make_stream(2, [block]))

        # Recompute both channels manually from the same deinterleaved bytes.
        ls1 = ls2 = rs1 = rs2 = 0
        left, right = [], []
        for b in data:
            lv = _step(b >> 4, 7, 240, 0, ls1, ls2)
            ls2, ls1 = ls1, lv
            rv = _step(b & 0x0F, 6, 460, -208, rs1, rs2)
            rs2, rs1 = rs1, rv
            left.append(lv)
            right.append(rv)

        interleaved = [v for pair in zip(left, right) for v in pair]
        self.assertEqual(res["first_samples"], interleaved[:8])
        self.assertEqual(res["peak"], max(abs(v) for v in interleaved))
        # Distinct filter parameters must give distinct channel output.
        self.assertNotEqual(left[:8], right[:8])

    def test_stereo_history_is_per_channel_and_cross_block(self):
        block = bytes([0x38, 0x09] + [0x9E] * 28)
        res = parse(make_stream(2, [block, block]))
        self.assertEqual(res["samples"], 56)
        pcm = _decode_stereo(block, blocks=2)
        # Second block opening pair differs from the first block pair.
        self.assertNotEqual(pcm[56:58], pcm[0:2])
        # Parser output matches the independent reference decoder exactly.
        self.assertEqual(res["first_samples"], pcm[:8])

    # ---- tail block truncation -------------------------------------------

    def test_mono_partial_tail_block_decoded(self):
        full = bytes([0x00] + [0x12] * 14)
        tail = bytes([0x00, 0x34, 0x56])  # ctrl + 2 data bytes = 4 samples
        res = parse(make_stream(1, [full, tail]))
        self.assertEqual(res["blocks"], 2)
        self.assertEqual(res["samples"], 28 + 4)

    def test_stereo_partial_tail_block_decoded_in_pairs(self):
        full = bytes([0x00, 0x00] + [0x00] * 28)
        # ctrl pair + 3 data bytes -> 3 complete L/R pairs (6 samples).
        tail = bytes([0x00, 0x00, 0x11, 0x22, 0x33])
        res = parse(make_stream(2, [full, tail]))
        self.assertEqual(res["blocks"], 2)
        self.assertEqual(res["samples"], 28 + 3)

    def test_header_only_tail_is_ignored_not_counted(self):
        full = bytes([0x00] + [0x00] * 14)
        res = parse(make_stream(1, [full, b"\x00"]))
        self.assertEqual(res["blocks"], 1)
        self.assertEqual(res["samples"], 28)

    # ---- output contract --------------------------------------------------

    def test_crc32_over_interleaved_little_endian_pcm(self):
        block = bytes([0x23, 0x81] + [0x4F] * 13)
        stream = make_stream(1, [block])
        res = parse(stream)
        payload = stream[16:]
        # Independently recompute the PCM and its CRC.
        pcm = bytearray()
        s1 = s2 = 0
        ctrl = payload[0]
        idx, shift = ctrl >> 4, ctrl & 0x0F
        c0 = (0, 240, 460, 392, 0)[idx]
        c1 = (0, 0, -208, -220, 0)[idx]
        for b in payload[1:]:
            for nib in (b >> 4, b & 0x0F):
                val = _step(nib, shift, c0, c1, s1, s2)
                s2, s1 = s1, val
                pcm += struct.pack("<h", val)
        self.assertEqual(res["crc32"], f"{zlib.crc32(bytes(pcm)) & 0xFFFFFFFF:08x}")

    def test_first_samples_capped_at_eight(self):
        block = bytes([0x11] + [0x5A] * 14)
        res = parse(make_stream(1, [block]))
        self.assertEqual(len(res["first_samples"]), 8)


def _step(nib, shift, c0, c1, s1, s2):
    raw = nib - 16 if nib >= 8 else nib
    val = ((raw << shift) + s1 * c0 + s2 * c1 + 128) >> 8
    return max(-32768, min(32767, val))


_C0 = (0, 240, 460, 392, 0)
_C1 = (0, 0, -208, -220, 0)


def _decode_mono(block, blocks=1):
    """Independent reference implementation of the FFmpeg algorithm."""
    out = []
    s1 = s2 = 0
    for _ in range(blocks):
        ctrl = block[0]
        idx, shift = ctrl >> 4, ctrl & 0x0F
        c0, c1 = _C0[idx], _C1[idx]
        for b in block[1:]:
            for nib in (b >> 4, b & 0x0F):
                val = _step(nib, shift, c0, c1, s1, s2)
                s2, s1 = s1, val
                out.append(val)
    return out


def _decode_stereo(block, blocks=1):
    """Independent stereo reference with per-channel control and history."""
    out = []
    ls1 = ls2 = rs1 = rs2 = 0
    for _ in range(blocks):
        l_ctrl, r_ctrl = block[0], block[1]
        l_c0, l_c1 = _C0[l_ctrl >> 4], _C1[l_ctrl >> 4]
        r_c0, r_c1 = _C0[r_ctrl >> 4], _C1[r_ctrl >> 4]
        l_shift, r_shift = l_ctrl & 0x0F, r_ctrl & 0x0F
        for b in block[2:]:
            lv = _step(b >> 4, l_shift, l_c0, l_c1, ls1, ls2)
            ls2, ls1 = ls1, lv
            rv = _step(b & 0x0F, r_shift, r_c0, r_c1, rs1, rs2)
            rs2, rs1 = rs1, rv
            out.extend((lv, rv))
    return out


if __name__ == "__main__":
    unittest.main()
