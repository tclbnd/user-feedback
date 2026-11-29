import pathlib
import struct
import unittest
import zlib

from v210kit.v210 import parse, V210Error

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"

# Sample positions inside one 16-byte group (U0 Y0 V0 Y1 U1 Y2 V1 Y3 U2 Y4 V2 Y5).
LUMA_POS = (1, 3, 5, 7, 9, 11)
CHROMA_U_POS = (0, 4, 8)
CHROMA_V_POS = (2, 6, 10)


def pack_group(vals):
    """Pack 12 10-bit samples into one 16-byte v210 group."""
    words = [
        vals[i] | (vals[i + 1] << 10) | (vals[i + 2] << 20)
        for i in range(0, 12, 3)
    ]
    return struct.pack("<IIII", *words)


def make_frame(width, height, stride, seed=0):
    """Build one frame payload laid out with ``stride`` bytes per row.

    Returns (payload, y, u, v) with the expected 10-bit plane samples.
    """
    full, tail = divmod(width, 6)
    row_bytes = (full + (1 if tail else 0)) * 16
    assert stride >= row_bytes
    payload = bytearray()
    y, u, v = [], [], []
    n = seed
    for _ in range(height):
        row = bytearray()
        for _ in range(full):
            vals = [(n + i) & 0x3FF for i in range(12)]
            n += 12
            row += pack_group(vals)
            y += [vals[i] for i in LUMA_POS]
            u += [vals[i] for i in CHROMA_U_POS]
            v += [vals[i] for i in CHROMA_V_POS]
        if tail:
            vals = [(n + i) & 0x3FF for i in range(12)]
            n += 12
            row += pack_group(vals)
            pairs = (tail + 1) // 2
            y += [vals[i] for i in LUMA_POS[:tail]]
            u += [vals[i] for i in CHROMA_U_POS[:pairs]]
            v += [vals[i] for i in CHROMA_V_POS[:pairs]]
        row += bytes(stride - len(row))
        payload += row
    return bytes(payload), y, u, v


def build(fourcc, width, height, custom_stride, frames):
    """Assemble a .v210 container from raw frame payloads."""
    out = bytearray(b"V210")
    out += fourcc.encode("latin1")
    out += struct.pack("<HHhH", width, height, custom_stride, len(frames))
    for f in frames:
        out += struct.pack("<I", len(f)) + f
    return bytes(out)


def crc_of(samples):
    data = struct.pack(f"<{len(samples)}H", *samples) if samples else b""
    return f"{zlib.crc32(data) & 0xFFFFFFFF:08x}"


class V210Tests(unittest.TestCase):
    # ---- bundled examples -------------------------------------------------
    def test_aligned_48(self):
        r = parse((EX / "aligned_48.v210").read_bytes())
        self.assertEqual(r["fourcc"], "v210")
        self.assertEqual(r["width"], 48)
        self.assertEqual(r["height"], 2)
        self.assertEqual(r["frames"], 1)
        self.assertEqual(r["strides"], [128])
        self.assertEqual(r["info_skipped"], 0)
        self.assertEqual(r["first_y"], [75, 94, 113, 132, 151, 170, 189, 208])
        self.assertEqual(r["crc32"], "9b246d16")

    def test_odd_tail_c210(self):
        r = parse((EX / "odd_tail_c210.v210").read_bytes())
        self.assertEqual(r["fourcc"], "C210")
        self.assertEqual(r["width"], 11)
        self.assertEqual(r["height"], 3)
        self.assertEqual(r["frames"], 1)
        # 11 % 6 != 0 -> padded up to one 48-pixel block.
        self.assertEqual(r["strides"], [128])
        self.assertEqual(r["info_skipped"], 1)
        self.assertEqual(r["first_y"], [86, 105, 124, 143, 162, 181, 200, 219])
        self.assertEqual(r["y_crc32"], "a9849190")
        self.assertEqual(r["u_crc32"], "ab0d806b")
        self.assertEqual(r["v_crc32"], "11aa30d6")
        self.assertEqual(r["crc32"], "5c78bb77")

    # ---- header validation ------------------------------------------------
    def test_bad_magic(self):
        with self.assertRaises(V210Error):
            parse(b"BAD!" + b"\x00" * 20)

    def test_short_header(self):
        with self.assertRaises(V210Error):
            parse(b"V210")

    def test_non_bytes_input(self):
        with self.assertRaises(V210Error):
            parse("V210....")
        # bytearray is accepted
        data = (EX / "aligned_48.v210").read_bytes()
        self.assertEqual(parse(bytearray(data))["crc32"], "9b246d16")

    def test_unsupported_fourcc(self):
        payload, _, _, _ = make_frame(6, 1, 16)
        with self.assertRaises(V210Error):
            parse(build("X210", 6, 1, 0, [payload]))

    def test_invalid_dimensions(self):
        payload, _, _, _ = make_frame(6, 1, 16)
        with self.assertRaises(V210Error):
            parse(build("v210", 0, 1, 0, [payload]))
        with self.assertRaises(V210Error):
            parse(build("v210", 6, 0, 0, [payload]))

    # ---- tail pixel unpacking ---------------------------------------------
    def test_tail_pixels_1_to_5(self):
        for tail in (1, 2, 3, 4, 5):
            width = 6 + tail
            with self.subTest(tail=tail):
                payload, y, u, v = make_frame(width, 2, 32)
                r = parse(build("v210", width, 2, 32, [payload]))
                self.assertEqual(r["strides"], [32])
                self.assertEqual(r["first_y"], y[:8])
                self.assertEqual(r["y_crc32"], crc_of(y))
                self.assertEqual(r["u_crc32"], crc_of(u))
                self.assertEqual(r["v_crc32"], crc_of(v))
                self.assertEqual(len(y), width * 2)
                self.assertEqual(len(u), ((width + 1) // 2) * 2)
                self.assertEqual(len(v), len(u))

    # ---- stride auto-detection ---------------------------------------------
    def test_auto_stride_ladder(self):
        cases = [(48, 128), (24, 64), (12, 32), (6, 16),
                 (96, 256), (11, 128), (50, 256)]
        for width, stride in cases:
            with self.subTest(width=width):
                payload, y, u, v = make_frame(width, 2, stride)
                r = parse(build("v210", width, 2, 0, [payload]))
                self.assertEqual(r["strides"], [stride])
                self.assertEqual(r["y_crc32"], crc_of(y))
                self.assertEqual(r["u_crc32"], crc_of(u))
                self.assertEqual(r["v_crc32"], crc_of(v))

    # ---- explicit custom stride --------------------------------------------
    def test_custom_stride_explicit(self):
        payload, y, u, v = make_frame(6, 3, 48)  # 16 bytes used + 32 padding
        r = parse(build("v210", 6, 3, 48, [payload]))
        self.assertEqual(r["strides"], [48])
        self.assertEqual(r["y_crc32"], crc_of(y))
        self.assertEqual(r["u_crc32"], crc_of(u))
        self.assertEqual(r["v_crc32"], crc_of(v))

    def test_custom_stride_unaligned(self):
        payload, _, _, _ = make_frame(6, 1, 16)
        with self.assertRaises(V210Error):
            parse(build("v210", 6, 1, 24, [payload]))  # not multiple of 16

    def test_custom_stride_too_small(self):
        payload, _, _, _ = make_frame(12, 1, 32)
        with self.assertRaises(V210Error):
            parse(build("v210", 12, 1, 16, [payload]))  # < 32 bytes needed

    # ---- strideless mode ----------------------------------------------------
    def test_strideless(self):
        payload, y, u, v = make_frame(4, 3, 16)  # rows packed back to back
        r = parse(build("v210", 4, 3, -1, [payload]))
        self.assertEqual(r["strides"], [0])
        self.assertEqual(r["y_crc32"], crc_of(y))
        self.assertEqual(r["u_crc32"], crc_of(u))
        self.assertEqual(r["v_crc32"], crc_of(v))

    def test_strideless_odd_width_rejected(self):
        payload, _, _, _ = make_frame(6, 1, 16)
        with self.assertRaises(V210Error):
            parse(build("v210", 5, 1, -1, [payload]))

    def test_strideless_truncated(self):
        payload, _, _, _ = make_frame(4, 2, 16)
        with self.assertRaises(V210Error):
            parse(build("v210", 4, 3, -1, [payload]))  # need 3 rows, have 2

    # ---- bxy2 strideless fallback -------------------------------------------
    def test_bxy2_strideless_fallback(self):
        payload, y, u, v = make_frame(4, 2, 16)
        r = parse(build("bxy2", 4, 2, 0, [payload]))
        self.assertEqual(r["fourcc"], "bxy2")
        self.assertEqual(r["strides"], [0])
        self.assertEqual(r["y_crc32"], crc_of(y))
        self.assertEqual(r["u_crc32"], crc_of(u))
        self.assertEqual(r["v_crc32"], crc_of(v))

    def test_bxy2_rejects_explicit_stride(self):
        payload, _, _, _ = make_frame(4, 1, 16)
        with self.assertRaises(V210Error):
            parse(build("bxy2", 4, 1, 16, [payload]))

    # ---- C210 INFO prefix ----------------------------------------------------
    def test_c210_info_prefix_skipped(self):
        payload, y, u, v = make_frame(6, 2, 16)
        frame = b"INFO" + bytes(60) + payload
        r = parse(build("C210", 6, 2, 0, [frame]))
        self.assertEqual(r["info_skipped"], 1)
        self.assertEqual(r["y_crc32"], crc_of(y))
        self.assertEqual(r["u_crc32"], crc_of(u))
        self.assertEqual(r["v_crc32"], crc_of(v))

    def test_c210_missing_info_magic(self):
        payload, _, _, _ = make_frame(6, 2, 16)
        frame = b"JUNK" + bytes(60) + payload
        with self.assertRaises(V210Error):
            parse(build("C210", 6, 2, 0, [frame]))

    def test_c210_prefix_truncated(self):
        payload, _, _, _ = make_frame(6, 2, 16)
        with self.assertRaises(V210Error):
            parse(build("C210", 6, 2, 0, [payload]))  # no 64-byte prefix

    # ---- truncation / packet table -------------------------------------------
    def test_truncated_frame_packet(self):
        payload, _, _, _ = make_frame(6, 1, 16)
        data = build("v210", 6, 1, 0, [payload])
        with self.assertRaises(V210Error):
            parse(data[:-4])

    def test_truncated_frame_size_table(self):
        payload, _, _, _ = make_frame(6, 1, 16)
        data = build("v210", 6, 1, 0, [payload])
        hdr = bytearray(data[:16])
        struct.pack_into("<H", hdr, 14, 2)  # claim 2 frames, only 1 present
        with self.assertRaises(V210Error):
            parse(bytes(hdr) + data[16:])

    def test_frame_too_small_for_geometry(self):
        payload, _, _, _ = make_frame(6, 1, 16)
        with self.assertRaises(V210Error):
            parse(build("v210", 6, 2, 0, [payload]))  # need 2 rows

    # ---- multi-frame ----------------------------------------------------------
    def test_multi_frame(self):
        f0, y0, u0, v0 = make_frame(12, 2, 32, seed=0)
        f1, y1, u1, v1 = make_frame(12, 2, 32, seed=48)
        r = parse(build("v210", 12, 2, 0, [f0, f1]))
        self.assertEqual(r["frames"], 2)
        self.assertEqual(r["strides"], [32, 32])
        self.assertEqual(r["first_y"], y0[:8])
        self.assertEqual(r["y_crc32"], crc_of(y0 + y1))
        self.assertEqual(r["u_crc32"], crc_of(u0 + u1))
        self.assertEqual(r["v_crc32"], crc_of(v0 + v1))


if __name__ == "__main__":
    unittest.main()
