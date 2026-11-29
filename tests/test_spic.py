import pathlib
import struct
import unittest
import zlib

from spickit.spic import (
    HEADER_SIZE,
    MAGIC,
    PACKING_MIXED_RLE,
    PACKING_RAW,
    SpicError,
    decode,
    parse,
)

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"

# R/G/B/A channel masks.
MASK_R, MASK_G, MASK_B, MASK_A = 0x80, 0x40, 0x20, 0x10
MASK_RGB = MASK_R | MASK_G | MASK_B
MASK_RG = MASK_R | MASK_G


# --------------------------------------------------------------------------
# Minimal PIC builder used to synthesise fixtures for every decoder path.
# --------------------------------------------------------------------------
def make_header(width, height, fields=3):
    header = bytearray(HEADER_SIZE)
    struct.pack_into(">If", header, 0, MAGIC, 3.14)
    header[8:16] = b"softimag"
    header[88:92] = b"PICT"
    struct.pack_into(">HHfHH", header, 92, width, height, 1.0, fields, 0)
    return bytes(header)


def make_packet(chained, packing, mask):
    # All packets are 8 bytes: chained flag, size(=8), packing, channel mask.
    return bytes((1 if chained else 0, 8, packing, mask))


def encode_literal(values, nch):
    """Emit one literal RLE run (values is a flat interleaved byte list)."""
    count = len(values) // nch
    assert 1 <= count <= 128
    return bytes([count - 1]) + bytes(values)


def encode_short_repeat(pixel, nch, count):
    assert 1 <= count <= 127
    return bytes([0x80 + (count - 1)]) + bytes(pixel)


def encode_long_repeat(pixel, nch, count):
    assert 1 <= count <= 0xFFFF
    return b"\xff" + struct.pack(">H", count) + bytes(pixel)


def rle_scanline(runs):
    """Join pre-encoded RLE runs into a scanline payload."""
    return b"".join(runs)


def build_pic(width, height, packet_specs):
    """Build a PIC byte string.

    ``packet_specs`` is a list of ``(mask, packing, rows)`` where ``rows`` is
    a list of per-row payload bytes (already encoded for RLE packets, or raw
    interleaved bytes for RAW packets).  Rows are stored interleaved across
    packets exactly like a real file.
    """
    out = bytearray(make_header(width, height))
    count = len(packet_specs)
    for i, (mask, packing, _rows) in enumerate(packet_specs):
        out += make_packet(chained=(i < count - 1), packing=packing, mask=mask)
    for y in range(height):
        for mask, packing, rows in packet_specs:
            out += rows[y]
    return bytes(out)


class ExampleFileTests(unittest.TestCase):
    def test_rgb_raw(self):
        r = parse((EX / "rgb_raw.pic").read_bytes())
        self.assertEqual(r["width"], 8)
        self.assertEqual(r["height"], 4)
        self.assertEqual(r["fields"], 3)
        self.assertEqual(r["packet_count"], 1)
        self.assertFalse(r["has_alpha"])
        self.assertEqual(r["pixels"], 32)
        # Every alpha sample is the opaque default.
        info, canvas = decode((EX / "rgb_raw.pic").read_bytes())
        self.assertEqual(canvas[3::4], b"\xff" * 32)
        self.assertEqual(r["picture_crc32"], "ad2d27f7")

    def test_rgba_chained_rle(self):
        data = (EX / "rgba_chained_rle.pic").read_bytes()
        r = parse(data)
        self.assertEqual((r["width"], r["height"]), (16, 6))
        self.assertEqual(r["packet_count"], 2)
        self.assertTrue(r["has_alpha"])
        self.assertEqual(r["pixels"], 96)
        # Row 0 opens with six repeated opaque (200,40,80) pixels.
        self.assertEqual(
            r["first_row"][:6], [[200, 40, 80, 255]] * 6
        )
        info, canvas = decode(data)
        masks = [p["mask"] for p in info["packets"]]
        self.assertEqual(masks, [MASK_RGB, MASK_A])
        self.assertTrue(all(p["packing"] == PACKING_MIXED_RLE for p in info["packets"]))
        self.assertEqual(
            r["picture_crc32"],
            "%08x" % (zlib.crc32(canvas) & 0xFFFFFFFF),
        )

    def test_bad_magic(self):
        with self.assertRaises(SpicError):
            parse(b"\x00" * 120)


class HeaderTests(unittest.TestCase):
    def test_truncated_header(self):
        with self.assertRaises(SpicError):
            parse(make_header(4, 4)[: HEADER_SIZE - 1])

    def test_bad_id_tag(self):
        header = bytearray(make_header(2, 2))
        header[88:92] = b"XXXX"
        blob = header + make_packet(False, PACKING_RAW, MASK_RGB)
        with self.assertRaises(SpicError):
            parse(blob)

    def test_non_bytes_rejected(self):
        with self.assertRaises(SpicError):
            parse("not bytes")

    def test_zero_dimensions_rejected(self):
        header = make_header(0, 4)
        blob = header + make_packet(False, PACKING_RAW, MASK_R)
        with self.assertRaises(SpicError):
            parse(blob)


class PacketChainTests(unittest.TestCase):
    def test_duplicate_channel_rejected(self):
        blob = (
            make_header(2, 1)
            + make_packet(True, PACKING_RAW, MASK_RGB)
            + make_packet(False, PACKING_RAW, MASK_R)
        )
        with self.assertRaises(SpicError) as ctx:
            parse(blob)
        self.assertIn("duplicate", str(ctx.exception))

    def test_unknown_packing_rejected(self):
        blob = make_header(2, 1) + make_packet(False, 9, MASK_RGB)
        with self.assertRaises(SpicError):
            parse(blob)

    def test_bad_packet_size_rejected(self):
        header = make_header(2, 1)
        packet = bytes((0, 16, PACKING_RAW, MASK_RGB))
        with self.assertRaises(SpicError):
            parse(header + packet)

    def test_reserved_mask_bits_rejected(self):
        blob = make_header(2, 1) + make_packet(False, PACKING_RAW, 0x01)
        with self.assertRaises(SpicError):
            parse(blob)

    def test_empty_mask_rejected(self):
        blob = make_header(2, 1) + make_packet(False, PACKING_RAW, 0x00)
        with self.assertRaises(SpicError):
            parse(blob)

    def test_chain_never_terminates_rejected(self):
        # Four packets all flagged "another follows" -> chain runs away.
        blob = make_header(1, 1) + b"".join(
            make_packet(True, PACKING_RAW, mask)
            for mask in (MASK_R, MASK_G, MASK_B, MASK_A)
        )
        with self.assertRaises(SpicError):
            parse(blob)

    def test_truncated_packet_rejected(self):
        blob = make_header(2, 1) + b"\x01\x08\x02"
        with self.assertRaises(SpicError):
            parse(blob)

    def test_arbitrary_channel_combination_rg(self):
        # R and G channels only, a single multi-channel RLE packet.
        width, height = 4, 2
        pixel = [10, 20]
        rows = [
            rle_scanline([encode_short_repeat(pixel, 2, width)])
            for _ in range(height)
        ]
        blob = build_pic(width, height, [(MASK_RG, PACKING_MIXED_RLE, rows)])
        info, canvas = decode(blob)
        self.assertEqual(info["packet_count"], 1)
        self.assertFalse(info["has_alpha"])
        self.assertEqual(info["packets"][0]["channels"], [0, 1])
        for i in range(width * height):
            self.assertEqual(canvas[i * 4 : i * 4 + 4], bytearray([10, 20, 0, 255]))

    def test_three_chained_packets_g_b_a(self):
        # Separate single-channel packets in a non-canonical G, B, A order.
        width, height = 3, 1
        g_rows = [rle_scanline([encode_literal([1, 2, 3], 1)])]
        b_rows = [rle_scanline([encode_short_repeat([7], 1, width)])]
        a_rows = [rle_scanline([encode_long_repeat([9], 1, width)])]
        blob = build_pic(
            width,
            height,
            [
                (MASK_G, PACKING_MIXED_RLE, g_rows),
                (MASK_B, PACKING_MIXED_RLE, b_rows),
                (MASK_A, PACKING_MIXED_RLE, a_rows),
            ],
        )
        info, canvas = decode(blob)
        self.assertEqual(info["packet_count"], 3)
        self.assertTrue(info["has_alpha"])
        expected = [(0, 1, 7, 9), (0, 2, 7, 9), (0, 3, 7, 9)]
        got = [tuple(canvas[i * 4 : i * 4 + 4]) for i in range(width)]
        self.assertEqual(got, expected)

    def test_mixed_raw_and_rle_packets(self):
        # RAW alpha packet chained after an RLE RGB packet.
        width, height = 4, 2
        rgb_rows = [
            rle_scanline([
                encode_literal([1, 2, 3, 4, 5, 6], 3),
                encode_short_repeat([7, 8, 9], 3, 2),
            ])
            for _ in range(height)
        ]
        alpha_rows = [bytes([10 * (y + 1) + x for x in range(width)]) for y in range(height)]
        blob = build_pic(
            width,
            height,
            [
                (MASK_RGB, PACKING_MIXED_RLE, rgb_rows),
                (MASK_A, PACKING_RAW, alpha_rows),
            ],
        )
        info, canvas = decode(blob)
        self.assertEqual([p["packing"] for p in info["packets"]],
                         [PACKING_MIXED_RLE, PACKING_RAW])
        self.assertEqual(tuple(canvas[0:4]), (1, 2, 3, 10))
        self.assertEqual(tuple(canvas[12:16]), (7, 8, 9, 13))
        self.assertEqual(tuple(canvas[(width + 2) * 4 : (width + 3) * 4]), (7, 8, 9, 22))


class RleDecodeTests(unittest.TestCase):
    def test_literal_run_boundaries(self):
        # One literal run of exactly 128 pixels (control 0x7F).
        width = 128
        values = [(i * 2) & 0xFF for i in range(width)]
        rows = [rle_scanline([encode_literal(values, 1)])]
        blob = build_pic(width, 1, [(MASK_R, PACKING_MIXED_RLE, rows)])
        _info, canvas = decode(blob)
        self.assertEqual(canvas[0::4], bytes(values))

    def test_short_repeat_boundaries(self):
        # Maximum short repeat: 127 pixels via control 0xFE.
        width = 127
        rows = [rle_scanline([encode_short_repeat([42], 1, width)])]
        blob = build_pic(width, 1, [(MASK_R, PACKING_MIXED_RLE, rows)])
        _info, canvas = decode(blob)
        self.assertEqual(canvas[0::4], bytes([42]) * width)

    def test_extended_long_repeat(self):
        width = 300  # far beyond the 127-pixel short-run limit
        rows = [rle_scanline([encode_long_repeat([77], 1, width)])]
        blob = build_pic(width, 1, [(MASK_R, PACKING_MIXED_RLE, rows)])
        info, canvas = decode(blob)
        self.assertEqual(canvas[0::4], bytes([77]) * width)
        self.assertEqual(info["width"], width)

    def test_extended_repeat_with_multichannel_tuple(self):
        width = 260
        pixel = [11, 22, 33]
        rows = [rle_scanline([encode_long_repeat(pixel, 3, width)])]
        blob = build_pic(width, 1, [(MASK_RGB, PACKING_MIXED_RLE, rows)])
        _info, canvas = decode(blob)
        for i in range(width):
            self.assertEqual(canvas[i * 4 : i * 4 + 3], bytearray(pixel))
        self.assertEqual(canvas[3::4], b"\xff" * width)

    def test_mixed_run_types_in_one_scanline(self):
        width = 10
        # 3 literal + 2 short repeat + 5 extended long repeat pixels.
        literal = [1, 2, 3, 4, 5, 6]  # 2 pixels, 3 channels each
        runs = [
            encode_literal(literal, 3),
            encode_short_repeat([9, 8, 7], 3, 2),
            encode_long_repeat([5, 5, 5], 3, 6),
        ]
        rows = [rle_scanline(runs)]
        blob = build_pic(width, 1, [(MASK_RGB, PACKING_MIXED_RLE, rows)])
        _info, canvas = decode(blob)
        expected = [
            (1, 2, 3), (4, 5, 6),
            (9, 8, 7), (9, 8, 7),
        ] + [(5, 5, 5)] * 6
        got = [tuple(canvas[i * 4 : i * 4 + 3]) for i in range(width)]
        self.assertEqual(got, expected)

    def test_overflow_literal_run_rejected(self):
        width = 4
        bad = rle_scanline([encode_literal([0] * (5 * 3), 3)])  # 5 > 4 pixels
        blob = build_pic(width, 1, [(MASK_RGB, PACKING_MIXED_RLE, [bad])])
        with self.assertRaises(SpicError) as ctx:
            decode(blob)
        self.assertIn("overflow", str(ctx.exception))

    def test_overflow_short_repeat_rejected(self):
        width = 4
        bad = rle_scanline([encode_short_repeat([1], 1, 5)])
        blob = build_pic(width, 1, [(MASK_R, PACKING_MIXED_RLE, [bad])])
        with self.assertRaises(SpicError):
            decode(blob)

    def test_overflow_extended_repeat_rejected(self):
        width = 4
        bad = rle_scanline([encode_long_repeat([1], 1, 5)])
        blob = build_pic(width, 1, [(MASK_R, PACKING_MIXED_RLE, [bad])])
        with self.assertRaises(SpicError):
            decode(blob)

    def test_overflow_on_second_run_rejected(self):
        width = 4
        # First run fills 3 pixels, second pushes to 6.
        bad = rle_scanline([
            encode_short_repeat([1], 1, 3),
            encode_short_repeat([2], 1, 3),
        ])
        blob = build_pic(width, 1, [(MASK_R, PACKING_MIXED_RLE, [bad])])
        with self.assertRaises(SpicError):
            decode(blob)

    def test_zero_extended_run_rejected(self):
        width = 4
        bad = b"\xff" + struct.pack(">H", 0) + b"\x01"
        blob = build_pic(width, 1, [(MASK_R, PACKING_MIXED_RLE, [bad])])
        with self.assertRaises(SpicError):
            decode(blob)

    def test_truncated_literal_payload_rejected(self):
        width = 4
        # Claims 4 RGB pixels but only supplies 6 of the 12 bytes.
        bad = bytes([3]) + bytes([0] * 6)
        blob = build_pic(width, 1, [(MASK_RGB, PACKING_MIXED_RLE, [bad])])
        with self.assertRaises(SpicError):
            decode(blob)

    def test_truncated_extended_length_rejected(self):
        width = 4
        bad = b"\xff\x01"  # only one of the two length bytes
        blob = build_pic(width, 1, [(MASK_R, PACKING_MIXED_RLE, [bad])])
        with self.assertRaises(SpicError):
            decode(blob)

    def test_truncated_control_byte_rejected(self):
        width = 4
        bad = encode_short_repeat([1], 1, 4)
        blob = build_pic(width, 1, [(MASK_R, PACKING_MIXED_RLE, [bad[:-1]])])
        with self.assertRaises(SpicError):
            decode(blob)

    def test_raw_scanline_truncation_rejected(self):
        width = 4
        rows = [bytes([0, 0, 0])]  # only 3 of 4 RGB samples
        blob = build_pic(width, 1, [(MASK_RGB, PACKING_RAW, rows)])
        with self.assertRaises(SpicError):
            decode(blob)

    def test_round_trip_against_reference_canvas(self):
        width, height = 5, 3
        # Independent reference RGBA canvas with distinct values everywhere.
        ref = bytearray(width * height * 4)
        for i in range(width * height):
            ref[i * 4 + 0] = (i * 7) & 0xFF
            ref[i * 4 + 1] = (i * 11 + 1) & 0xFF
            ref[i * 4 + 2] = (i * 13 + 2) & 0xFF
            ref[i * 4 + 3] = (i * 17 + 3) & 0xFF
        rgb_rows, alpha_rows = [], []
        for y in range(height):
            rgb_flat, alpha_flat = [], []
            for x in range(width):
                o = (y * width + x) * 4
                rgb_flat += [ref[o], ref[o + 1], ref[o + 2]]
                alpha_flat.append(ref[o + 3])
            rgb_rows.append(rle_scanline([encode_literal(rgb_flat, 3)]))
            alpha_rows.append(rle_scanline([encode_literal(alpha_flat, 1)]))
        blob = build_pic(
            width,
            height,
            [
                (MASK_RGB, PACKING_MIXED_RLE, rgb_rows),
                (MASK_A, PACKING_MIXED_RLE, alpha_rows),
            ],
        )
        _info, canvas = decode(blob)
        self.assertEqual(bytes(canvas), bytes(ref))


if __name__ == "__main__":
    unittest.main()

