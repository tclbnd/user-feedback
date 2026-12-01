"""Unit tests for ilbmkit.ilbm (EA IFF 85 / Amiga ILBM decoder).

The suite builds small ILBM streams in memory with a tiny writer so that
every feature of the decoder (chunk alignment, ByteRun1, odd widths, mask
planes, transparent colour, EHB/HAM6/HAM8 and all validation paths) is
exercised independently of the checked-in examples.
"""
import json
import pathlib
import struct
import subprocess
import sys
import unittest
import zlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from ilbmkit.ilbm import IlbmError, byterun1_decompress, decode_planar, parse

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"
ROOT = EX.parent

DOCUMENTED_KEYS = {
    "width", "height", "n_planes", "compression", "masking",
    "transparent_color", "mode", "palette_colors", "pixels",
    "first_row", "picture_crc32",
}

CAMG_EHB = 0x0080
CAMG_HAM = 0x0800


# ---------------------------------------------------------------------------
# Test-only ILBM writer helpers
# ---------------------------------------------------------------------------

def iff_chunk(cid, payload):
    """Wrap payload in an IFF chunk with big-endian size and word padding."""
    pad = b"\x00" if len(payload) % 2 else b""
    return cid + struct.pack(">I", len(payload)) + bytes(payload) + pad


def file_from_chunks(chunks, *, form_size=None, form_type=b"ILBM",
                     magic=b"FORM", tail=b""):
    content = form_type + b"".join(chunks)
    size = len(content) if form_size is None else form_size
    return magic + struct.pack(">I", size) + content + tail


def byterun1_encode(src):
    """Minimal ByteRun1/PackBits encoder used by the tests."""
    src = bytes(src)
    out = bytearray()
    i = 0
    n = len(src)
    while i < n:
        j = i + 1
        while j < n and src[j] == src[i] and j - i < 128:
            j += 1
        run = j - i
        if run >= 3:  # RLE packet: opcode 257 - count encodes 1-count
            out.append(257 - run)
            out.append(src[i])
            i = j
        else:         # literal packet, at most 128 bytes
            end = min(i + 128, n)
            block = src[i:end]
            out.append(len(block) - 1)
            out.extend(block)
            i = end
    return bytes(out)


def encode_planes(width, height, planes, index_rows, mask_rows=None):
    """Pack colour indices (and optional mask rows) into interleaved planes."""
    row_bytes = (width + 7) // 8
    body = bytearray()
    for y in range(height):
        for p in range(planes):
            plane = bytearray(row_bytes)
            bit = 1 << p
            for x in range(width):
                if index_rows[y][x] & bit:
                    plane[x >> 3] |= 0x80 >> (x & 7)
            body.extend(plane)
        if mask_rows is not None:
            mask_plane = bytearray(row_bytes)
            for x in range(width):
                if mask_rows[y][x]:
                    mask_plane[x >> 3] |= 0x80 >> (x & 7)
            body.extend(mask_plane)
    return bytes(body)


def make_ilbm(width, height, planes, palette, index_rows, *,
              masking=0, compression=0, camg=None, transparent=0,
              anno=None, mask_rows=None, body_bytes=None, extra_chunks=()):
    """Build a complete FORM ILBM byte string from decoded-style inputs."""
    if body_bytes is None:
        body_bytes = encode_planes(
            width, height, planes, index_rows,
            mask_rows if masking == 1 else None,
        )
        if compression == 1:
            body_bytes = byterun1_encode(body_bytes)

    bmhd = struct.pack(
        ">HHhhBBBBHBBHH",
        width, height, 0, 0, planes, masking, compression, 0,
        transparent & 0xFFFF, 10, 11, width, height,
    )
    chunks = [iff_chunk(b"BMHD", bmhd)]
    if anno is not None:
        chunks.append(iff_chunk(b"ANNO", anno))
    for cid, payload in extra_chunks:
        chunks.append(iff_chunk(cid, payload))
    cmap = b"".join(bytes((r, g, b)) for r, g, b in palette)
    chunks.append(iff_chunk(b"CMAP", cmap))
    if camg is not None:
        chunks.append(iff_chunk(b"CAMG", struct.pack(">I", camg)))
    chunks.append(iff_chunk(b"BODY", body_bytes))
    return file_from_chunks(chunks)


def expected_crc(rows_rgb):
    raw = b"".join(bytes(pixel) for row in rows_rgb for pixel in row)
    return f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}"


def palette_gradient(n, seed=0):
    return [((i * 17 + seed) & 0xFF, (255 - i * 7) & 0xFF,
             (i * 37 + seed * 3) & 0xFF) for i in range(n)]


# ---------------------------------------------------------------------------
# Checked-in examples (the original smoke tests, strengthened)
# ---------------------------------------------------------------------------

class IlbmTests(unittest.TestCase):
    def test_uncompressed_indexed_example(self):
        res = parse((EX / "checker_uncomp.ilbm").read_bytes())
        self.assertEqual(res["width"], 16)
        self.assertEqual(res["height"], 4)
        self.assertEqual(res["n_planes"], 4)
        self.assertEqual(res["compression"], "none")
        self.assertEqual(res["masking"], 0)
        self.assertIsNone(res["transparent_color"])
        self.assertEqual(res["mode"], "indexed")
        self.assertEqual(res["palette_colors"], 16)
        self.assertEqual(res["pixels"], 64)
        self.assertEqual(set(res), DOCUMENTED_KEYS)
        # Golden CRC of the original decoder output (regression lock).
        self.assertEqual(res["picture_crc32"], "c9f96407")
        self.assertEqual(res["first_row"][0], [0, 255, 20])
        self.assertEqual(res["first_row"][7], [119, 150, 23])

    def test_ham6_example(self):
        res = parse((EX / "sunset_ham6.ilbm").read_bytes())
        self.assertEqual(res["width"], 10)       # non-16-aligned width
        self.assertEqual(res["height"], 4)
        self.assertEqual(res["n_planes"], 6)
        self.assertEqual(res["compression"], "byterun1")
        self.assertEqual(res["masking"], 0)
        self.assertIsNone(res["transparent_color"])
        self.assertEqual(res["mode"], "ham6")
        self.assertEqual(res["palette_colors"], 16)
        self.assertEqual(res["pixels"], 40)
        self.assertEqual(set(res), DOCUMENTED_KEYS)
        # Canonical HAM6 semantics: per-row reset to palette[0] and
        # 4->8 bit nibble replication (data 15 -> channel 255).
        self.assertEqual(res["first_row"], [
            [30, 50, 90], [30, 255, 90], [30, 255, 136],
            [170, 255, 136], [90, 95, 160], [51, 95, 160],
            [51, 119, 160], [51, 119, 204],
        ])
        self.assertEqual(res["picture_crc32"], "28ae4647")

    def test_reject_bad_header(self):
        with self.assertRaises(IlbmError):
            parse(b"NOT_IFF_DATA")

    def test_reject_non_bytes(self):
        with self.assertRaises(IlbmError):
            parse("not bytes")  # type: ignore[arg-type]
        with self.assertRaises(IlbmError):
            parse(None)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# ByteRun1
# ---------------------------------------------------------------------------

class ByteRun1Tests(unittest.TestCase):
    def test_literal_packet(self):
        # opcode 2 -> 3 literal bytes
        self.assertEqual(byterun1_decompress(bytes([2]) + b"abc"), b"abc")

    def test_rle_packet(self):
        # opcode 255 (-1) -> two copies of the following byte
        self.assertEqual(byterun1_decompress(bytes([255, 0xAA])), b"\xaa\xaa")
        # opcode 129 (-127) -> 128 copies
        out = byterun1_decompress(bytes([129, 0x7E]))
        self.assertEqual(len(out), 128)
        self.assertTrue(all(b == 0x7E for b in out))

    def test_noop_and_mixed_stream(self):
        stream = bytes([
            0, 0x10,        # literal: one byte 0x10
            0x80,           # no-op
            254, 0x02,      # RLE opcode -2 -> 3 copies of 0x02
            1, 0x41, 0x42,  # literal: two bytes
        ])
        self.assertEqual(
            byterun1_decompress(stream),
            b"\x10\x02\x02\x02\x41\x42",
        )

    def test_truncated_literal(self):
        with self.assertRaises(IlbmError):
            byterun1_decompress(bytes([5, 1, 2]))  # needs 6 literal bytes

    def test_truncated_rle(self):
        with self.assertRaises(IlbmError):
            byterun1_decompress(bytes([200]))    # missing repeated byte

    def test_roundtrip_encoder(self):
        samples = [
            b"", b"a", b"ab", b"abc", b"aaaa", b"abcabc" * 4,
            bytes(range(256)) * 2, b"z" * 200,
        ]
        for src in samples:
            encoded = byterun1_encode(src)
            self.assertEqual(
                byterun1_decompress(encoded), src,
                msg=f"roundtrip failed for {src[:20]!r}...",
            )


# ---------------------------------------------------------------------------
# Container framing / chunk alignment / validation
# ---------------------------------------------------------------------------

class ContainerTests(unittest.TestCase):
    def test_odd_sized_chunks_are_padded(self):
        # ANNO payload of length 3 is odd -> one pad byte must be skipped.
        data = make_ilbm(
            8, 1, 1, [(0, 0, 0), (255, 255, 255)],
            [[0, 1, 0, 1, 0, 1, 0, 1]],
            anno=b"odd",
        )
        res = parse(data)
        self.assertEqual(res["width"], 8)
        self.assertEqual(res["mode"], "indexed")
        self.assertEqual(res["first_row"][0], [0, 0, 0])
        self.assertEqual(res["first_row"][1], [255, 255, 255])

    def test_trailing_bytes_after_form_ignored(self):
        data = make_ilbm(
            8, 1, 1, [(10, 20, 30), (40, 50, 60)],
            [[0, 1, 1, 0, 0, 1, 1, 0]],
        )
        golden = parse(data)["picture_crc32"]
        res = parse(data + b"TRAILING-BYTES-AFTER-FORM")
        self.assertEqual(res["picture_crc32"], golden)

    def test_short_file(self):
        with self.assertRaises(IlbmError):
            parse(b"FORM")

    def test_wrong_form_type(self):
        with self.assertRaises(IlbmError):
            parse(file_from_chunks([], form_type=b"XXXX"))

    def test_truncated_form_declared_size(self):
        data = b"FORM" + struct.pack(">I", 100) + b"ILBM" + b"\x00" * 10
        with self.assertRaises(IlbmError):
            parse(data)

    def test_chunk_size_overruns_form(self):
        bad_chunk = b"BMHD" + struct.pack(">I", 20) + b"\x00" * 10
        with self.assertRaises(IlbmError):
            parse(file_from_chunks([bad_chunk]))

    def test_truncated_bmhd(self):
        bmhd_short = iff_chunk(b"BMHD", b"\x00" * 10)
        cmap = iff_chunk(b"CMAP", bytes([0, 0, 0]))
        body = iff_chunk(b"BODY", b"\x00")
        with self.assertRaises(IlbmError):
            parse(file_from_chunks([bmhd_short, cmap, body]))

    def test_missing_cmap(self):
        bmhd = struct.pack(">HHhhBBBBHBBHH", 16, 1, 0, 0, 1, 0, 0, 0,
                           0, 10, 11, 16, 1)
        data = file_from_chunks([
            iff_chunk(b"BMHD", bmhd),
            iff_chunk(b"BODY", b"\x00\x00"),
        ])
        with self.assertRaises(IlbmError):
            parse(data)

    def test_invalid_cmap_length(self):
        bmhd = struct.pack(">HHhhBBBBHBBHH", 8, 1, 0, 0, 1, 0, 0, 0,
                           0, 10, 11, 8, 1)
        data = file_from_chunks([
            iff_chunk(b"BMHD", bmhd),
            iff_chunk(b"CMAP", b"\x00\x01"),
            iff_chunk(b"BODY", b"\x00"),
        ])
        with self.assertRaises(IlbmError):
            parse(data)

    def test_unknown_chunks_skipped(self):
        data = make_ilbm(
            4, 1, 1, [(0, 0, 0), (255, 255, 255)],
            [[0, 1, 0, 1]],
            extra_chunks=[(b"ANNO", b"x" * 7), (b"ZZZZ", b"y" * 2)],
        )
        self.assertEqual(parse(data)["pixels"], 4)


# ---------------------------------------------------------------------------
# Planar scanning, odd widths, validation
# ---------------------------------------------------------------------------

class PlanarTests(unittest.TestCase):
    def test_odd_width_ignores_padding_bits(self):
        width, height, planes = 13, 2, 2
        palette = [(0, 0, 0), (255, 0, 0), (0, 255, 0), (0, 0, 255)]
        rows = [[(x + y) % 4 for x in range(width)] for y in range(height)]
        body = bytearray(encode_planes(width, height, planes, rows))
        row_bytes = (width + 7) // 8  # 2 bytes; low 3 bits of last byte pad
        # Set every padding bit (x = 13, 14, 15) to 1 in every plane.
        for y in range(height):
            for p in range(planes):
                off = (y * planes + p) * row_bytes + (row_bytes - 1)
                body[off] |= 0x07
        data = make_ilbm(width, height, planes, palette, rows,
                         body_bytes=bytes(body))
        res = parse(data)
        self.assertEqual((res["width"], res["height"], res["pixels"]),
                         (13, 2, 26))
        expected_rgb = [[palette[v] for v in row] for row in rows]
        self.assertEqual(res["first_row"], [list(c) for c in expected_rgb[0][:8]])
        self.assertEqual(res["picture_crc32"], expected_crc(expected_rgb))

    def test_palette_index_out_of_range(self):
        data = make_ilbm(
            2, 1, 2, [(0, 0, 0), (255, 255, 255)],
            [[3, 0]],
        )
        with self.assertRaises(IlbmError):
            parse(data)

    def test_invalid_dimensions_and_plane_count(self):
        palette = [(0, 0, 0)]
        with self.assertRaises(IlbmError):
            parse(make_ilbm(0, 1, 1, palette, [[0]]))
        with self.assertRaises(IlbmError):
            parse(make_ilbm(8, 1, 9, palette, [[0] * 8]))

    def test_unsupported_masking_and_compression(self):
        palette = [(0, 0, 0), (255, 255, 255)]
        with self.assertRaises(IlbmError):
            parse(make_ilbm(8, 1, 1, palette, [[0] * 8], masking=4))
        with self.assertRaises(IlbmError):
            parse(make_ilbm(8, 1, 1, palette, [[0] * 8], compression=2))

    def test_truncated_uncompressed_body(self):
        data = make_ilbm(16, 1, 1, [(0, 0, 0), (255, 255, 255)],
                         [[0] * 16], body_bytes=b"\x00")  # need 2 bytes
        with self.assertRaises(IlbmError):
            parse(data)

    def test_truncated_compressed_body(self):
        data = make_ilbm(
            8, 1, 1, [(0, 0, 0), (255, 255, 255)], [[0] * 8],
            compression=1, body_bytes=b"\x0a",  # literal packet missing bytes
        )
        with self.assertRaises(IlbmError):
            parse(data)

    def test_compressed_matches_uncompressed(self):
        width, height, planes = 10, 3, 3
        palette = palette_gradient(8)
        rows = [[(x + 2 * y) % 8 for x in range(width)] for y in range(height)]
        raw = parse(make_ilbm(width, height, planes, palette, rows,
                              compression=0))
        packed = parse(make_ilbm(width, height, planes, palette, rows,
                                  compression=1))
        self.assertEqual(packed["compression"], "byterun1")
        self.assertEqual(packed["picture_crc32"], raw["picture_crc32"])
        self.assertEqual(packed["first_row"], raw["first_row"])

    def test_decode_planar_helper_with_mask(self):
        width, height, planes = 16, 2, 1
        rows = [
            [1, 0, 1, 0, 1, 0, 1, 0, 0, 1, 0, 1, 0, 1, 0, 1],
            [0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 1, 0, 0, 0, 1, 0],
        ]
        masks = [
            [0] * 8 + [1] * 8,
            [0, 0, 1, 1, 0, 0, 1, 1, 0, 1, 0, 0, 0, 1, 0, 0],
        ]
        body = encode_planes(width, height, planes, rows, masks)
        out_rows, out_masks = decode_planar(
            body, width, height, planes, (width + 7) // 8, masking=1)
        self.assertEqual(out_rows, rows)
        self.assertEqual(out_masks, masks)


# ---------------------------------------------------------------------------
# Masking and transparent colour
# ---------------------------------------------------------------------------

class MaskingTests(unittest.TestCase):
    def test_mask_plane_stride(self):
        width, height, planes = 16, 2, 1
        palette = [(0, 0, 0), (255, 255, 255)]
        rows = [
            [1, 0, 1, 0, 1, 0, 1, 0, 0, 1, 0, 1, 0, 1, 0, 1],
            [0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 1, 0, 0, 0, 1, 0],
        ]
        masks = [
            [0] * 8 + [1] * 8,
            [0, 0, 1, 1, 0, 0, 1, 1, 0, 1, 0, 0, 0, 1, 0, 0],
        ]
        data = make_ilbm(width, height, planes, palette, rows,
                         masking=1, mask_rows=masks)
        res = parse(data)
        self.assertEqual(res["masking"], 1)
        self.assertIsNone(res["transparent_color"])
        self.assertEqual(res["mode"], "indexed")
        # Row 0 starts with index 1 -> white, index 0 -> black ...
        self.assertEqual(res["first_row"][:4],
                         [[255, 255, 255], [0, 0, 0],
                          [255, 255, 255], [0, 0, 0]])
        expected_rgb = [[palette[v] for v in row] for row in rows]
        self.assertEqual(res["picture_crc32"], expected_crc(expected_rgb))

    def test_mask_plane_truncated(self):
        # masking=1, 8x2, 1 plane needs 2 rows * (1 colour + 1 mask) bytes.
        data = make_ilbm(8, 2, 1, [(0, 0, 0), (255, 255, 255)],
                         [[0] * 8, [1] * 8], masking=1,
                         body_bytes=b"\xaa\xf0")  # only one scan line pair
        with self.assertRaises(IlbmError):
            parse(data)

    def test_transparent_color_number(self):
        palette = [(10, 20, 30), (200, 100, 50), (1, 2, 3), (4, 5, 6)]
        rows = [[0, 1, 2, 3]]
        data = make_ilbm(4, 1, 2, palette, rows,
                         masking=2, transparent=3)
        res = parse(data)
        self.assertEqual(res["masking"], 2)
        self.assertEqual(res["transparent_color"], 3)
        # RGB24 CRC still covers the underlying rendered colours.
        self.assertEqual(res["picture_crc32"],
                         expected_crc([[palette[v] for v in rows[0]]]))

    def test_no_masking_has_no_transparent_color(self):
        data = make_ilbm(4, 1, 1, [(0, 0, 0), (255, 255, 255)],
                         [[0, 1, 0, 1]], masking=0, transparent=9)
        res = parse(data)
        self.assertEqual(res["masking"], 0)
        self.assertIsNone(res["transparent_color"])


# ---------------------------------------------------------------------------
# EHB / HAM6 / HAM8 modes
# ---------------------------------------------------------------------------

class ModeTests(unittest.TestCase):
    def test_ehb_half_bright(self):
        palette = palette_gradient(32)
        rows = [[0, 1, 32, 33]]  # 32/33 -> registers 0/1, halved
        data = make_ilbm(4, 1, 6, palette, rows, camg=CAMG_EHB)
        res = parse(data)
        self.assertEqual(res["mode"], "ehb")
        self.assertEqual(res["n_planes"], 6)
        self.assertEqual(res["palette_colors"], 32)

        def ehb_color(index):
            r, g, b = palette[index & 0x1F]
            if index & 0x20:
                r >>= 1
                g >>= 1
                b >>= 1
            return [r, g, b]

        expected = [ehb_color(v) for v in rows[0]]
        # Explicit checks against palette_gradient: pal0=(0,255,0),
        # pal1=(17,248,37); half-bright copies shift each channel right.
        self.assertEqual(expected, [
            [0, 255, 0],
            [17, 248, 37],
            [0, 127, 0],
            [8, 124, 18],
        ])
        self.assertEqual(res["first_row"], expected)
        self.assertEqual(res["picture_crc32"],
                         expected_crc([[tuple(c) for c in expected]]))

    def test_ehb_requires_six_planes(self):
        data = make_ilbm(4, 1, 5, palette_gradient(32), [[0, 1, 2, 3]],
                         camg=CAMG_EHB)
        with self.assertRaises(IlbmError):
            parse(data)

    def test_ham6_operations(self):
        palette = palette_gradient(16)
        palette[0] = (10, 20, 30)
        # codes: direct pal0; modify R with d=15 -> 255;
        # modify G with d=10 -> 170; modify B with d=3 -> 51.
        rows = [[0x00, 0x1F, 0x2A, 0x33]]
        data = make_ilbm(4, 1, 6, palette, rows, camg=CAMG_HAM)
        res = parse(data)
        self.assertEqual(res["mode"], "ham6")
        self.assertEqual(res["first_row"], [
            [10, 20, 30], [255, 20, 30], [255, 170, 30], [255, 170, 51],
        ])
        self.assertEqual(res["picture_crc32"], expected_crc([[
            (10, 20, 30), (255, 20, 30), (255, 170, 30), (255, 170, 51),
        ]]))

    def test_ham6_hold_resets_per_scanline(self):
        palette = palette_gradient(16)
        palette[0] = (1, 2, 3)
        rows = [
            [0x00, 0x3F],   # pal0; B-mod d=15 -> B=255
            [0x2A, 0x00],   # G-mod d=10 from reset pal0 -> G=170; pal0
        ]
        data = make_ilbm(2, 2, 6, palette, rows, camg=CAMG_HAM)
        res = parse(data)
        self.assertEqual(res["mode"], "ham6")
        expected = [
            (1, 2, 3), (1, 2, 255),
            (1, 170, 3), (1, 2, 3),
        ]
        self.assertEqual(res["picture_crc32"], expected_crc([expected[:2],
                                                              expected[2:]]))

    def test_ham6_compressed(self):
        palette = palette_gradient(16)
        palette[0] = (10, 20, 30)
        rows = [[0x00, 0x1F, 0x2A, 0x33]]
        raw = parse(make_ilbm(4, 1, 6, palette, rows, camg=CAMG_HAM,
                              compression=0))
        packed = parse(make_ilbm(4, 1, 6, palette, rows, camg=CAMG_HAM,
                                 compression=1))
        self.assertEqual(packed["compression"], "byterun1")
        self.assertEqual(packed["picture_crc32"], raw["picture_crc32"])
        self.assertEqual(packed["first_row"], raw["first_row"])

    def test_ham8_operations(self):
        palette = palette_gradient(64)
        palette[0] = (1, 2, 3)
        palette[5] = (40, 50, 60)
        # 8-bit codes: top 2 bits command, low 6 bits data.
        rows = [[0x00, 0x7F, 0xA0, 0xD0, 0x05]]
        data = make_ilbm(5, 1, 8, palette, rows, camg=CAMG_HAM)
        res = parse(data)
        self.assertEqual(res["mode"], "ham8")
        self.assertEqual(res["n_planes"], 8)
        self.assertEqual(res["first_row"], [
            [1, 2, 3],        # direct palette[0]
            [255, 2, 3],      # R modify d=63 -> expand6 -> 255
            [255, 130, 3],    # G modify d=32 -> (32<<2)|(32>>4) = 130
            [255, 130, 65],   # B modify d=16 -> (16<<2)|(16>>4) = 65
            [40, 50, 60],     # direct palette[5]
        ])
        self.assertEqual(res["picture_crc32"], expected_crc([[
            (1, 2, 3), (255, 2, 3), (255, 130, 3),
            (255, 130, 65), (40, 50, 60),
        ]]))

    def test_ham_requires_supported_plane_count(self):
        palette = palette_gradient(16)
        for planes in (4, 7):
            data = make_ilbm(4, 1, planes, palette, [[0] * 4],
                             camg=CAMG_HAM)
            with self.assertRaises(IlbmError):
                parse(data)

    def test_ham_ehb_conflict(self):
        data = make_ilbm(4, 1, 6, palette_gradient(32), [[0] * 4],
                         camg=CAMG_HAM | CAMG_EHB)
        with self.assertRaises(IlbmError):
            parse(data)


# ---------------------------------------------------------------------------
# End-to-end CLI verification against examples/
# ---------------------------------------------------------------------------

class IlbminfoCliTests(unittest.TestCase):
    def test_cli_reports_both_examples_as_json(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "ilbminfo.py"),
             str(EX / "checker_uncomp.ilbm"),
             str(EX / "sunset_ham6.ilbm")],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(len(report), 2)
        by_file = {pathlib.Path(item["file"]).name: item for item in report}
        self.assertNotIn("error", by_file["checker_uncomp.ilbm"])
        self.assertEqual(by_file["checker_uncomp.ilbm"]["picture_crc32"],
                         "c9f96407")
        self.assertNotIn("error", by_file["sunset_ham6.ilbm"])
        self.assertEqual(by_file["sunset_ham6.ilbm"]["mode"], "ham6")
        self.assertEqual(by_file["sunset_ham6.ilbm"]["picture_crc32"],
                         "28ae4647")

    def test_cli_reports_missing_file_as_error_entry(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "ilbminfo.py"),
             str(EX / "does_not_exist.ilbm")],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(len(report), 1)
        self.assertIn("error", report[0])


if __name__ == "__main__":
    unittest.main()
