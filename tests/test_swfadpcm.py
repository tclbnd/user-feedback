import struct
import unittest
import zlib
from pathlib import Path

from swfadpcmkit.swfadpcm import (
    INDEX_TABLE,
    STEP_TABLE,
    SwfAdpcmError,
    _expand_code,
    parse,
)


class _BitWriter:
    """MSB-first bit writer matching the SWF ADPCM bitstream layout."""

    def __init__(self):
        self.bits = []

    def write_bits(self, value, n):
        for i in range(n - 1, -1, -1):
            self.bits.append((value >> i) & 1)

    def write_sbits(self, value, n):
        if value < 0:
            value += 1 << n
        self.write_bits(value, n)

    def bytes(self):
        out = bytearray()
        for i in range(0, len(self.bits), 8):
            chunk = self.bits[i:i + 8]
            byte = 0
            for j, bit in enumerate(chunk):
                byte |= bit << (7 - j)
            out.append(byte)
        return bytes(out)


def build_stream(sample_rate, channels, code_bits, blocks, flags=0,
                 extra_bytes=b""):
    """Build a .swfa container from per-block (predictor, index, frames).

    Every frame is a tuple with one code per channel, e.g. ``(code,)`` for
    mono or ``(left_code, right_code)`` for stereo.
    """
    bw = _BitWriter()
    bw.write_bits(code_bits - 2, 2)
    for predictor, step_index, frames in blocks:
        for ch in range(channels):
            bw.write_sbits(predictor[ch], 16)
            bw.write_bits(step_index[ch], 6)
        for frame in frames:
            for ch in range(channels):
                bw.write_bits(frame[ch], code_bits)
    payload = bw.bytes()
    header = b"SWFADPCM" + struct.pack(
        "<HBBI", sample_rate, channels, flags, len(payload)
    )
    return header + payload + extra_bytes


def reference_decode(channels, code_bits, blocks):
    """Independent reference decoder producing interleaved PCM samples."""
    pcm = []
    for predictor, step_index, frames in blocks:
        predictors = list(predictor)
        indices = list(step_index)
        pcm.extend(predictors)
        for frame in frames:
            for ch in range(channels):
                predictors[ch], indices[ch] = _expand_code(
                    frame[ch], code_bits, predictors[ch], indices[ch]
                )
                pcm.append(predictors[ch])
    return pcm


class TestExampleStreams(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.swfa"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertIn(res["code_bits"], (2, 3, 4, 5))
            self.assertGreater(res["samples"], 0)
            self.assertEqual(res["blocks"], 1)
            self.assertEqual(len(res["crc32"]), 8)

    def test_4bit_mono_example_values(self):
        path = (
            Path(__file__).resolve().parent.parent
            / "examples" / "swf_4bit_mono.swfa"
        )
        res = parse(path.read_bytes())
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["code_bits"], 4)
        self.assertEqual(res["samples"], 13)
        self.assertEqual(res["first_samples"][0], 320)
        self.assertEqual(res["peak"], 355)

    def test_3bit_stereo_example_values(self):
        path = (
            Path(__file__).resolve().parent.parent
            / "examples" / "swf_3bit_stereo.swfa"
        )
        res = parse(path.read_bytes())
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["code_bits"], 3)
        # 1 initial sample + 8 delta frames per channel.
        self.assertEqual(res["samples"], 9)
        # Interleaved L/R ordering.
        self.assertEqual(res["first_samples"][:4],
                         [-32768, 32767, -32768, 32767])
        self.assertEqual(res["peak"], 32768)


class TestAllCodeWidths(unittest.TestCase):
    def test_mono_each_width(self):
        for code_bits in (2, 3, 4, 5):
            frames = [
                (0b0000_0001 & ((1 << code_bits) - 1),),
                ((1 << (code_bits - 1)) | 1,),  # negative, lowest magnitude
                ((1 << code_bits) - 1,),         # max magnitude, negative
            ]
            blocks = [((1000,), (10,), frames)]
            data = build_stream(8000, 1, code_bits, blocks)
            res = parse(data)
            self.assertEqual(res["code_bits"], code_bits)
            self.assertEqual(res["blocks"], 1)
            # 1 initial + 3 real frames; byte-alignment padding may add one
            # extra zero frame for widths whose frame size does not fill the
            # final byte (2/4-bit mono).
            self.assertGreaterEqual(res["samples"], 4)
            expected = reference_decode(1, code_bits, blocks)
            self.assertEqual(res["first_samples"][:4], expected)
            self.assertEqual(res["peak"], max(abs(s) for s in res["first_samples"]))
            packed = struct.pack("<%dh" % res["samples"],
                                 *res["first_samples"][:res["samples"]])
            self.assertEqual(res["crc32"],
                             "%08x" % (zlib.crc32(packed) & 0xFFFFFFFF))

    def test_stereo_interleaving_and_independent_state(self):
        for code_bits in (2, 3, 4, 5):
            frames = [
                (1, 0),
                (0, (1 << (code_bits - 1)) | 1),
                ((1 << code_bits) - 1, 2 & ((1 << code_bits) - 1)),
            ]
            blocks = [((500, -500), (5, 20), frames)]
            data = build_stream(16000, 2, code_bits, blocks)
            res = parse(data)
            self.assertEqual(res["channels"], 2)
            self.assertGreaterEqual(res["samples"], 4)
            expected = reference_decode(2, code_bits, blocks)
            self.assertEqual(res["first_samples"][:8], expected[:8])
            # First two PCM values are the independent channel predictors.
            self.assertEqual(expected[0], 500)
            self.assertEqual(expected[1], -500)


class TestBlockBoundaries(unittest.TestCase):
    def test_two_blocks_reset_state_from_headers(self):
        code_bits = 4
        first_frames = [
            (0b1010,) if i == 0 else (0,) for i in range(4095)
        ]
        blocks = [
            ((100,), (0,), first_frames),
            ((-2000,), (40,), [(0,), (0b0111,), (0,)]),
        ]
        data = build_stream(11025, 1, code_bits, blocks)
        res = parse(data)
        self.assertEqual(res["blocks"], 2)
        # 4096 samples per full block + 4 samples (1 initial + 3) in tail.
        self.assertEqual(res["samples"], 4096 + 4)
        expected = reference_decode(1, code_bits, blocks)
        packed = struct.pack("<%dh" % len(expected), *expected)
        self.assertEqual(res["crc32"],
                         "%08x" % (zlib.crc32(packed) & 0xFFFFFFFF))
        # The second block restarts from its own predictor header.
        self.assertEqual(expected[4096], -2000)

    def test_full_block_then_tail_block_stereo(self):
        code_bits = 3
        first_frames = [(0, 0)] * 4095
        tail_frames = [(0b011, 0b100), (0, 0)]
        blocks = [
            ((10, -10), (0, 0), first_frames),
            ((200, -200), (12, 12), tail_frames),
        ]
        data = build_stream(16000, 2, code_bits, blocks)
        res = parse(data)
        self.assertEqual(res["blocks"], 2)
        # 4096 per full block, tail block has 1 initial + 2 deltas per channel.
        self.assertEqual(res["samples"], 4096 + 3)
        expected = reference_decode(2, code_bits, blocks)
        self.assertEqual(res["first_samples"], expected[:8])
        # The second block begins on the interleaved boundary with its own
        # per-channel predictor headers (state reset, L then R ordering).
        boundary = 4096 * 2
        self.assertEqual(expected[boundary], 200)
        self.assertEqual(expected[boundary + 1], -200)

    def test_stream_of_exactly_two_full_blocks(self):
        code_bits = 2
        blocks = [
            ((0,), (0,), [(0,)] * 4095),
            ((123,), (88,), [(3,)] * 4095),
        ]
        data = build_stream(8000, 1, code_bits, blocks)
        res = parse(data)
        self.assertEqual(res["blocks"], 2)
        self.assertEqual(res["samples"], 8192)


class TestTailTruncation(unittest.TestCase):
    def test_last_block_naturally_truncated(self):
        # Header + exactly two 4-bit mono frames (8 bits), no padding.
        blocks = [((0,), (0,), [(1,), (2,)])]
        data = build_stream(8000, 1, 4, blocks)
        res = parse(data)
        self.assertEqual(res["samples"], 3)

    def test_residual_padding_bits_decode_as_zero_frames(self):
        # The container only records a byte length, so sub-byte residual bits
        # are indistinguishable from real zero-valued data (FFmpeg behaves the
        # same): the final byte simply yields additional zero delta frames.
        bw = _BitWriter()
        bw.write_bits(4 - 2, 2)
        bw.write_sbits(0, 16)
        bw.write_bits(0, 6)
        bw.write_bits(0b1010, 4)
        bw.write_bits(0b101, 3)  # 3 residual bits, padded to a full byte
        payload = bw.bytes()
        data = (b"SWFADPCM" + struct.pack("<HBBI", 8000, 1, 0, len(payload))
                + payload)
        res = parse(data)
        self.assertEqual(res["blocks"], 1)
        # 24 header bits + 7 written bits = 31 -> one full 4-bit frame after
        # the header, plus the padding byte forms further zero frames.
        self.assertGreaterEqual(res["samples"], 2)

    def test_header_only_block_is_valid(self):
        bw = _BitWriter()
        bw.write_bits(4 - 2, 2)
        bw.write_sbits(42, 16)
        bw.write_bits(7, 6)
        payload = bw.bytes()
        data = (b"SWFADPCM" + struct.pack("<HBBI", 8000, 1, 0, len(payload))
                + payload)
        res = parse(data)
        self.assertEqual(res["samples"], 1)
        self.assertEqual(res["first_samples"], [42])
        self.assertEqual(res["peak"], 42)


class TestRejectInvalidInput(unittest.TestCase):
    def _header(self, rate=8000, channels=1, flags=0, payload_size=3,
                magic=b"SWFADPCM"):
        return magic + struct.pack("<HBBI", rate, channels, flags,
                                   payload_size)

    def test_reject_bad_magic(self):
        with self.assertRaises(SwfAdpcmError):
            parse(b"NOTASWFA" + b"\x00" * 16)

    def test_reject_short_container(self):
        with self.assertRaises(SwfAdpcmError):
            parse(b"SWFADPCM" + b"\x00")

    def test_reject_bad_sample_rate(self):
        with self.assertRaises(SwfAdpcmError):
            parse(self._header(rate=0) + b"\x00\x00\x00")

    def test_reject_bad_channel_count(self):
        with self.assertRaises(SwfAdpcmError):
            parse(self._header(channels=3) + b"\x00\x00\x00")

    def test_reject_nonzero_flags(self):
        with self.assertRaises(SwfAdpcmError):
            parse(self._header(flags=0x01) + b"\x00\x00\x00")

    def test_reject_payload_size_too_large(self):
        with self.assertRaises(SwfAdpcmError):
            parse(self._header(payload_size=99) + b"\x00\x00\x00")

    def test_reject_payload_size_too_small(self):
        # Declared payload shorter than the actual trailing bytes.
        good = build_stream(8000, 1, 4, [((0,), (0,), [(0,)])])
        declared = struct.unpack_from("<I", good, 12)[0]
        tampered = good[:12] + struct.pack("<I", declared - 1) + good[16:]
        with self.assertRaises(SwfAdpcmError):
            parse(tampered)

    def test_reject_trailing_bytes(self):
        good = build_stream(8000, 1, 4, [((0,), (0,), [(0,)])])
        with self.assertRaises(SwfAdpcmError):
            parse(good + b"\x00")

    def test_reject_payload_too_short_for_selector(self):
        with self.assertRaises(SwfAdpcmError):
            parse(self._header(payload_size=2) + b"\x00\x00")

    def test_reject_truncated_block_header_mono(self):
        # A mono block header needs 24 bits (2 selector + 16 predictor +
        # 6 index) = 3 bytes; supply only 2 bytes so the header cannot be read.
        bw = _BitWriter()
        bw.write_bits(2, 2)
        bw.write_sbits(100, 16)  # 18 bits; index entirely missing
        payload = bw.bytes()[:2]
        data = (b"SWFADPCM" + struct.pack("<HBBI", 8000, 1, 0, len(payload))
                + payload)
        with self.assertRaises(SwfAdpcmError):
            parse(data)

    def test_reject_header_missing_predictor_bytes(self):
        # Only the 2-bit selector survives: no room for any block header.
        payload = b"\x80"  # selector value 2 -> 4-bit codes
        data = (b"SWFADPCM" + struct.pack("<HBBI", 8000, 1, 0, len(payload))
                + payload)
        with self.assertRaises(SwfAdpcmError):
            parse(data)

    def test_truncated_second_block_header_is_tolerated_like_ffmpeg(self):
        # FFmpeg's bit reader returns zero for missing bits, so once a full
        # first block has decoded, an incomplete next header simply ends the
        # stream rather than raising: the completed block output is kept.
        blocks = [
            ((0,), (0,), [(0,)] * 4095),
            ((99,), (5,), []),
        ]
        good = build_stream(8000, 1, 4, blocks)
        payload = good[16:]
        cut = payload[:-1]  # remove one byte of the second block header
        data = (b"SWFADPCM" + struct.pack("<HBBI", 8000, 1, 0, len(cut))
                + cut)
        res = parse(data)
        self.assertEqual(res["blocks"], 1)
        self.assertEqual(res["samples"], 4096)

    def test_reject_truncated_first_block_header(self):
        # The very first block header cannot be read: always an error.
        bw = _BitWriter()
        bw.write_bits(3 - 2, 2)
        bw.write_sbits(7, 16)  # predictor present, 6-bit index missing
        payload = bw.bytes()[:2]
        data = (b"SWFADPCM" + struct.pack("<HBBI", 8000, 1, 0, len(payload))
                + payload)
        with self.assertRaises(SwfAdpcmError):
            parse(data)

    def test_step_index_boundary_values(self):
        # The 6-bit header field can only encode 0..63; valid values inside
        # the IMA table range (0..88) are accepted, the maximum works too.
        for index in (0, 63, 88):
            bw = _BitWriter()
            bw.write_bits(4 - 2, 2)
            bw.write_sbits(0, 16)
            bw.write_bits(index, 6)
            payload = bw.bytes()
            data = (b"SWFADPCM"
                    + struct.pack("<HBBI", 8000, 1, 0, len(payload))
                    + payload)
            res = parse(data)
            self.assertEqual(res["samples"], 1)

    def test_reject_truncated_stereo_header(self):
        # Stereo needs 44 header bits; supply only one full channel header.
        bw = _BitWriter()
        bw.write_bits(3 - 2, 2)
        bw.write_sbits(0, 16)
        bw.write_bits(0, 6)
        payload = bw.bytes()
        data = (b"SWFADPCM" + struct.pack("<HBBI", 8000, 2, 0, len(payload))
                + payload)
        with self.assertRaises(SwfAdpcmError):
            parse(data)

    def test_reject_non_bytes_input(self):
        with self.assertRaises(SwfAdpcmError):
            parse("not bytes")

    def test_accept_bytearray_input(self):
        data = bytearray(
            build_stream(8000, 1, 4, [((0,), (0,), [])])
        )
        res = parse(data)
        self.assertEqual(res["samples"], 1)


class TestDecoderPrimitives(unittest.TestCase):
    def test_index_tables_widths(self):
        for code_bits in (2, 3, 4, 5):
            self.assertEqual(len(INDEX_TABLE[code_bits]),
                             1 << (code_bits - 1))

    def test_step_index_clamped_to_table_range(self):
        # Maximum positive code walks the index up but never past 88.
        predictor, index = 0, 88
        for code_bits in (2, 3, 4, 5):
            p, i = _expand_code((1 << code_bits) - 1, code_bits,
                                predictor, index)
            self.assertLessEqual(i, 88)
            self.assertGreaterEqual(i, 0)
            self.assertGreaterEqual(p, -32768)
            self.assertLessEqual(p, 32767)

    def test_predictor_saturates_16bit(self):
        p, _ = _expand_code(0b0111, 4, 32767, 88)
        self.assertEqual(p, 32767)
        p, _ = _expand_code(0b1111, 4, -32768, 88)
        self.assertEqual(p, -32768)

    def test_step_table_length(self):
        self.assertEqual(len(STEP_TABLE), 89)


if __name__ == "__main__":
    unittest.main()
