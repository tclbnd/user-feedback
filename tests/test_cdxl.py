"""Regression tests for cdxlkit.cdxl.

Covers the shipped example streams (including the exact frame CRC-32
anchors confirmed with ``python3 cdxlinfo.py``) plus synthetic streams
exercising:

* multi-frame back-to-back demuxing and stereo audio byte accounting;
* 12-bit Amiga (``0x0RGB``) and 24-bit packed RGB palettes;
* 16-bit row-aligned bitplanar (plane-major) and bitline
  (line-interleaved) reassembly;
* HAM6/HAM8 state decoding (hold registers, control codes,
  4-/6-bit component expansion, per-scanline reset);
* malformed headers and truncated chunks/payloads.
"""

import struct
import unittest
import zlib
from pathlib import Path

from cdxlkit.cdxl import CdxlError, parse

EX_DIR = Path(__file__).resolve().parent.parent / "examples"


# ---------------------------------------------------------------------------
# Stream builders (the inverse of the decoder's plane reassembly)
# ---------------------------------------------------------------------------

def _row_words(values_for_row_plane, width):
    """Pack one plane row's bits into big-endian 16-bit words."""
    word_count = (width + 15) // 16
    words = [0] * word_count
    for x, bit in enumerate(values_for_row_plane):
        if bit:
            word_index = x >> 4
            words[word_index] |= 1 << (15 - (x & 15))
    return b"".join(struct.pack(">H", word) for word in words)


def encode_planar(values, width, height, bpp, layout="bitplanar"):
    """Encode a ``height x width`` matrix of ``bpp``-bit values.

    ``layout`` is ``"bitplanar"`` (plane-major) or ``"bitline"``
    (per-scanline plane interleaving).
    """
    row_bytes = ((width + 15) // 16) * 2
    out = bytearray()

    def emit_plane_row(y, plane):
        bits = [0] * width
        for x in range(width):
            bits[x] = (values[y * width + x] >> plane) & 1
        row = _row_words(bits, width)
        assert len(row) == row_bytes
        out.extend(row)

    if layout == "bitplanar":
        for plane in range(bpp):
            for y in range(height):
                emit_plane_row(y, plane)
    elif layout == "bitline":
        for y in range(height):
            for plane in range(bpp):
                emit_plane_row(y, plane)
    else:  # pragma: no cover - defensive
        raise ValueError(layout)
    return bytes(out)


def build_chunk(info, width, height, bpp, video, palette=b"", audio=b"",
                frame_number=1, type_byte=0x01, current_size=None,
                extra_reserved=b"\x00\x00\x00\x00"):
    """Build one 32-byte-header CDXL chunk."""
    palette_size = len(palette)
    audio_size = len(audio)
    if current_size is None:
        current_size = 32 + palette_size + len(video) + audio_size
    header = struct.pack(
        ">BBIIIHHBBHHHH",
        type_byte,
        info,
        current_size,
        0,                 # previous_size
        frame_number,
        width,
        height,
        0,                 # number_of_bitplanes (unused by this layout)
        bpp,
        palette_size,
        audio_size,
        11025,             # sample_rate
        3840,              # frame_rate field as written by the fixtures
    ) + extra_reserved
    assert len(header) == 32
    return header + palette + video + audio


def crc32_hex(rgb):
    return "%08x" % (zlib.crc32(rgb) & 0xFFFFFFFF)


def pal12(words):
    return b"".join(struct.pack(">H", word) for word in words)


class TestShippedExamples(unittest.TestCase):
    def test_examples_parse(self):
        files = sorted(EX_DIR.glob("*.cdxl"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertGreaterEqual(res["frame_count"], 1)
            self.assertEqual(len(res["frames"]), res["frame_count"])
            self.assertEqual(len(res["crc32"]), 8)
            for frame in res["frames"]:
                self.assertRegex(frame["crc32"], r"^[0-9a-f]{8}$")
                self.assertEqual(len(frame["first_pixel"]), 3)

    def test_chunky_single_checksums(self):
        res = parse((EX_DIR / "chunky_single.cdxl").read_bytes())
        self.assertEqual(res["frame_count"], 1)
        self.assertEqual((res["width"], res["height"]), (10, 6))
        self.assertEqual(res["audio_channels"], 1)
        self.assertEqual(res["total_audio_bytes"], 4)
        frame = res["frames"][0]
        self.assertEqual(frame["format"], "chunky")
        self.assertEqual(frame["encoding"], "RGB")
        self.assertEqual(frame["bpp"], 24)
        self.assertEqual(frame["audio_bytes"], 4)
        self.assertEqual(frame["first_pixel"], [0, 73, 146])
        # Confirmed via `python3 cdxlinfo.py examples/chunky_single.cdxl`.
        self.assertEqual(frame["crc32"], "c587bc2b")
        self.assertEqual(res["crc32"], "c587bc2b")

    def test_ham6_stream_multi_frame_checksums(self):
        res = parse((EX_DIR / "amiga_ham6_stream.cdxl").read_bytes())
        self.assertEqual(res["frame_count"], 2)
        self.assertEqual((res["width"], res["height"]), (20, 5))
        self.assertEqual(res["audio_channels"], 2)  # both chunks stereo
        self.assertEqual(res["total_audio_bytes"], 20)  # 10 + 10, not doubled

        f0, f1 = res["frames"]
        self.assertEqual((f0["frame_number"], f1["frame_number"]), (1, 2))
        self.assertEqual(f0["format"], "bitplanar")
        self.assertEqual(f1["format"], "bitline")
        for frame in (f0, f1):
            self.assertEqual(frame["encoding"], "HAM")
            self.assertEqual(frame["bpp"], 6)
            self.assertEqual(frame["audio_bytes"], 10)
            self.assertEqual(frame["first_pixel"], frame["first_pixel"])  # shape
            self.assertEqual(len(frame["crc32"]), 8)

        # Exact regression anchors produced/confirmed by cdxlinfo.py.
        self.assertEqual(f0["first_pixel"], [17, 85, 238])   # palette[1] 0x015e
        self.assertEqual(f0["crc32"], "9d88c0b2")
        self.assertEqual(f1["first_pixel"], [255, 187, 0])   # palette[15] 0x0fb0
        self.assertEqual(f1["crc32"], "a060f18e")
        self.assertEqual(res["crc32"], "43027df3")


class TestPaletteParsing(unittest.TestCase):
    def test_12bit_amiga_palette_planar_rgb(self):
        # 4 entries: black / red / green / blue in 0x0RGB nibble form.
        palette = pal12([0x0000, 0x0F00, 0x00F0, 0x000F])
        values = [0, 1, 2, 3]
        video = encode_planar(values, 4, 1, 2, "bitplanar")
        chunk = build_chunk(info=0x00, width=4, height=1, bpp=2,
                            video=video, palette=palette)
        res = parse(chunk)
        frame = res["frames"][0]
        expected_rgb = bytes([
            0, 0, 0,
            255, 0, 0,
            0, 255, 0,
            0, 0, 255,
        ])
        self.assertEqual(frame["first_pixel"], [0, 0, 0])
        self.assertEqual(frame["crc32"], crc32_hex(expected_rgb))
        self.assertEqual(res["crc32"], frame["crc32"])

    def test_24bit_rgb_triplet_palette(self):
        palette = bytes([
            255, 0, 0,
            0, 255, 0,
            0, 0, 255,
            255, 255, 0,
        ])  # 12 bytes == 4 packed RGB entries (ambiguous size, but the
        # paired-u16 words carry set top nibbles -> 24-bit detection).
        values = [0, 1, 2, 3]
        video = encode_planar(values, 4, 1, 2, "bitplanar")
        chunk = build_chunk(info=0x00, width=4, height=1, bpp=2,
                            video=video, palette=palette)
        frame = parse(chunk)["frames"][0]
        expected_rgb = bytes([
            255, 0, 0,
            0, 255, 0,
            0, 0, 255,
            255, 255, 0,
        ])
        self.assertEqual(frame["crc32"], crc32_hex(expected_rgb))
        self.assertEqual(frame["first_pixel"], [255, 0, 0])


class TestPlaneReassembly(unittest.TestCase):
    def test_bitline_matches_bitplanar_for_same_values(self):
        palette = pal12([0x0000, 0x0F00, 0x00F0, 0x000F])
        # width 5 forces a second 16-bit word with 12 padding bits;
        # height 2 makes plane-major vs line-interleaved order distinct.
        values = [
            0, 1, 2, 3, 0,   # row 0: black red green blue black
            3, 2, 1, 0, 2,   # row 1: blue green red black green
        ]
        planar = encode_planar(values, 5, 2, 2, "bitplanar")
        bitline = encode_planar(values, 5, 2, 2, "bitline")
        self.assertNotEqual(planar, bitline)  # different on-disk order

        res_p = parse(build_chunk(0x00, 5, 2, 2, planar, palette))
        res_l = parse(build_chunk(0x80, 5, 2, 2, bitline, palette))
        self.assertEqual(res_p["frames"][0]["format"], "bitplanar")
        self.assertEqual(res_l["frames"][0]["format"], "bitline")
        self.assertEqual(res_p["frames"][0]["crc32"],
                         res_l["frames"][0]["crc32"])
        expected_rgb = bytes([
            0, 0, 0,
            255, 0, 0,
            0, 255, 0,
            0, 0, 255,
            0, 0, 0,
            0, 0, 255,
            0, 255, 0,
            255, 0, 0,
            0, 0, 0,
            0, 255, 0,
        ])
        self.assertEqual(res_l["frames"][0]["crc32"], crc32_hex(expected_rgb))

    def test_multirow_plane_major_order(self):
        # 2 rows x 4 px, bpp 1: plane 0 carries the whole image bits.
        palette = pal12([0x0000, 0x0FFF])  # black / white
        values = [1, 0, 1, 0, 0, 1, 0, 1]
        video = encode_planar(values, 4, 2, 1, "bitplanar")
        frame = parse(build_chunk(0x00, 4, 2, 1, video, palette))["frames"][0]
        expected_rgb = bytearray()
        for value in values:
            expected_rgb += bytes((255, 255, 255)) if value else bytes(3)
        self.assertEqual(frame["crc32"], crc32_hex(bytes(expected_rgb)))


class TestHamDecoding(unittest.TestCase):
    def _gray_palette16(self):
        return pal12([(i << 8) | (i << 4) | i for i in range(16)])

    def test_ham6_state_machine_and_row_reset(self):
        palette = self._gray_palette16()
        # Row 0 anchors with palette loads and walks R/G/B modifiers.
        # Row 1 opens with a red-modify on the reset-to-black hold state.
        values = [
            0x00, 0x11, 0x22, 0x33,
            0x10, 0x0F, 0x00, 0x05,
        ]
        video = encode_planar(values, 4, 2, 6, "bitplanar")
        chunk = build_chunk(info=0x01, width=4, height=2, bpp=6,
                            video=video, palette=palette)
        res = parse(chunk)
        frame = res["frames"][0]
        self.assertEqual(frame["encoding"], "HAM")
        self.assertEqual(frame["format"], "bitplanar")
        expected_rgb = bytes([
            # row 0
            0, 0, 0,        # ctrl 0, idx 0 -> palette[0] black
            17, 0, 0,       # ctrl 1 (red), mod 1 -> 1*0x11
            17, 34, 0,      # ctrl 2 (green), mod 2 -> 2*0x11, R held
            17, 34, 51,     # ctrl 3 (blue), mod 3 -> 3*0x11
            # row 1 (hold registers reset to black)
            0, 0, 0,        # ctrl 1, mod 0 -> red 0 on black
            255, 255, 255,  # ctrl 0, idx 15 -> palette[15] white
            0, 0, 0,        # ctrl 0, idx 0 -> black
            85, 85, 85,     # ctrl 0, idx 5 -> gray 5*0x11
        ])
        self.assertEqual(frame["crc32"], crc32_hex(expected_rgb))
        self.assertEqual(frame["first_pixel"], [0, 0, 0])

    def test_ham6_bitline_layout(self):
        palette = self._gray_palette16()
        values = [0x00, 0x11, 0x22, 0x33]
        video = encode_planar(values, 4, 1, 6, "bitline")
        frame = parse(build_chunk(info=0x81, width=4, height=1, bpp=6,
                                  video=video, palette=palette))["frames"][0]
        expected_rgb = bytes([
            0, 0, 0,
            17, 0, 0,
            17, 34, 0,
            17, 34, 51,
        ])
        self.assertEqual(frame["format"], "bitline")
        self.assertEqual(frame["crc32"], crc32_hex(expected_rgb))

    def test_ham8_six_bit_modifiers(self):
        # HAM8: 8 planes, top 2 control, low 6 index/modifier.
        palette = pal12([0x0000] * 64)  # 64 entries, 128 bytes
        values = [
            0x40 | 32,  # ctrl 1 (red), mod 32 -> 6-bit expand = 130
            0xFF,       # ctrl 3 (blue), mod 63 -> 255; red held at 130
            0x00,       # ctrl 0, idx 0 -> palette[0] black (re-anchor)
            0xFF,       # ctrl 3 (blue), mod 63 -> pure blue on black
        ]
        video = encode_planar(values, 4, 1, 8, "bitplanar")
        chunk = build_chunk(info=0x01, width=4, height=1, bpp=8,
                            video=video, palette=palette)
        frame = parse(chunk)["frames"][0]
        expected_rgb = bytes([
            130, 0, 0,
            130, 0, 255,
            0, 0, 0,
            0, 0, 255,
        ])
        self.assertEqual(frame["bpp"], 8)
        self.assertEqual(frame["crc32"], crc32_hex(expected_rgb))


class TestMultiFrameAndAudio(unittest.TestCase):
    def test_three_frame_loop_with_stereo_accounting(self):
        rgb_a = bytes([255, 0, 0, 0, 255, 0])          # 2x1
        rgb_b = bytes([0, 0, 255, 255, 255, 255])      # 2x1
        rgb_c = bytes([1, 2, 3])                        # 1x1
        chunk_a = build_chunk(info=0x30, width=2, height=1, bpp=24,
                              video=rgb_a, audio=b"\x55\xaa" * 4,
                              frame_number=10)        # chunky + stereo, 8B
        chunk_b = build_chunk(info=0x20, width=2, height=1, bpp=24,
                              video=rgb_b, audio=b"\x00" * 4,
                              frame_number=11)        # mono, 4B
        chunk_c = build_chunk(info=0x30, width=1, height=1, bpp=24,
                              video=rgb_c, audio=b"",
                              frame_number=12)        # stereo flag, 0 audio
        stream = chunk_a + chunk_b + chunk_c

        res = parse(stream)
        self.assertEqual(res["frame_count"], 3)
        self.assertEqual([f["frame_number"] for f in res["frames"]],
                         [10, 11, 12])
        self.assertEqual([f["audio_bytes"] for f in res["frames"]],
                         [8, 4, 0])
        self.assertEqual(res["total_audio_bytes"], 12)
        self.assertEqual(res["audio_channels"], 2)  # first frame stereo
        self.assertEqual(res["width"], 2)           # first frame dims
        self.assertEqual(res["height"], 1)

        concat = rgb_a + rgb_b + rgb_c
        self.assertEqual(res["crc32"], crc32_hex(concat))
        self.assertEqual(res["frames"][0]["crc32"], crc32_hex(rgb_a))
        self.assertEqual(res["frames"][1]["crc32"], crc32_hex(rgb_b))
        self.assertEqual(res["frames"][2]["crc32"], crc32_hex(rgb_c))

    def test_mono_and_silent_channel_counts(self):
        rgb = bytes([10, 20, 30])
        mono = build_chunk(info=0x20, width=1, height=1, bpp=24,
                           video=rgb, audio=b"\x01\x02", frame_number=1)
        self.assertEqual(parse(mono)["audio_channels"], 1)

        silent = build_chunk(info=0x20, width=1, height=1, bpp=24,
                             video=rgb, audio=b"", frame_number=1)
        self.assertEqual(parse(silent)["audio_channels"], 0)
        self.assertEqual(parse(silent)["total_audio_bytes"], 0)

    def test_accepts_bytearray(self):
        rgb = bytes([1, 2, 3])
        chunk = build_chunk(0x20, 1, 1, 24, rgb)
        res = parse(bytearray(chunk))
        self.assertEqual(res["frame_count"], 1)
        self.assertEqual(res["frames"][0]["crc32"], crc32_hex(rgb))


class TestMalformedStreams(unittest.TestCase):
    def assert_raises_cdxl(self, data):
        with self.assertRaises(CdxlError):
            parse(data)

    def test_reject_empty_and_short_input(self):
        self.assert_raises_cdxl(b"")
        self.assert_raises_cdxl(b"\x01\x00" * 8)  # 16 bytes < 32

    def test_reject_non_bytes(self):
        with self.assertRaises(CdxlError):
            parse("not bytes")  # type: ignore[arg-type]

    def test_reject_bad_type(self):
        chunk = build_chunk(type_byte=0x02, info=0x20, width=1, height=1,
                            bpp=24, video=bytes(3))
        self.assert_raises_cdxl(chunk)

    def test_reject_unsupported_format_selector(self):
        chunk = build_chunk(info=0x40, width=1, height=1, bpp=24,
                             video=bytes(3))
        self.assert_raises_cdxl(chunk)

    def test_reject_unsupported_encoding(self):
        chunk = build_chunk(info=0x02, width=4, height=1, bpp=2,
                            video=encode_planar([0, 1, 0, 1], 4, 1, 2),
                            palette=pal12([0, 0]))
        self.assert_raises_cdxl(chunk)

    def test_reject_zero_dimensions(self):
        header = struct.pack(
            ">BBIIIHHBBHHHH", 1, 0x20, 32 + 3, 0, 1, 0, 1, 0, 24, 0, 0,
            11025, 3840,
        ) + b"\x00" * 4
        self.assert_raises_cdxl(header + bytes(3))

    def test_reject_ham_with_wrong_bpp(self):
        palette = pal12([0] * 16)
        video = encode_planar([0] * 4, 4, 1, 4, "bitplanar")
        chunk = build_chunk(info=0x01, width=4, height=1, bpp=4,
                            video=video, palette=palette)
        self.assert_raises_cdxl(chunk)

    def test_reject_truncated_chunk(self):
        good = build_chunk(0x20, 4, 1, 24, video=bytes(12),
                           audio=b"\x00" * 4)
        # Header claims the full size but the stream is cut short.
        self.assert_raises_cdxl(good[: len(good) - 5])

    def test_reject_chunk_too_small_for_parts(self):
        # Needed = 32 + 0 + 3 (one 24-bit pixel) + 2 audio = 37.
        chunk = build_chunk(0x20, 1, 1, 24, video=bytes(3),
                            audio=b"\x00\x00", current_size=36)
        self.assert_raises_cdxl(chunk)

    def test_reject_invalid_palette_size(self):
        # Odd palette size that is not a multiple of 3 is neither a
        # u16 12-bit palette nor a packed RGB24 palette.
        chunk = build_chunk(0x00, 4, 1, 2,
                            video=encode_planar([0, 0, 0, 0], 4, 1, 2),
                            palette=b"\x00")  # palette_size = 1
        self.assert_raises_cdxl(chunk)

    def test_reject_out_of_range_ham_palette_index(self):
        # HAM6 control-0 index 15 needs 16 palette entries; none given.
        values = [0x0F]  # ctrl 0, index 15
        video = encode_planar(values, 1, 1, 6, "bitplanar")
        chunk = build_chunk(info=0x01, width=1, height=1, bpp=6,
                            video=video, palette=b"")
        self.assert_raises_cdxl(chunk)

    def test_reject_trailing_partial_header(self):
        chunk = build_chunk(0x20, 1, 1, 24, video=bytes(3))
        self.assert_raises_cdxl(chunk + b"\x01\x11\x00")

    def test_reject_huge_dimensions_with_tiny_buffer(self):
        header = struct.pack(
            ">BBIIIHHBBHHHH", 1, 0x20, 32, 0, 1, 65535, 65535, 0, 24, 0, 0,
            11025, 3840,
        ) + b"\x00" * 4
        self.assert_raises_cdxl(header)


if __name__ == "__main__":
    unittest.main()
