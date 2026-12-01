"""Tests for the IBM Ultimotion (.ulti) decoder.

Covers the container parsing, the two OS/2 demo fixtures (golden CRCs),
the 8x8 superblock / 4x4 sub-block placement, YUV chroma plane order,
the reversed angle gradients, the MSB-first 2x8 mask pattern, the
one-shot 0x71 per-block chroma flag and the large-span 0x74 skip.
"""
import os
import struct
import unittest
import zlib

from ultikit.ulti import (
    GRAD_PATTERNS,
    QUAD_PATTERN,
    ULTI_CHROMAS,
    ULTI_LUMAS,
    UltiError,
    _put_grad,
    _put_pattern,
    decode_frame,
    parse,
)

EXAMPLES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "examples")


def pack(w, h, pkts):
    return (b"ULTISEQ0" + struct.pack("<HHH", w, h, len(pkts))
            + b"".join(struct.pack("<I", len(p)) + p for p in pkts))


def new_planes(w, h):
    cw, ch = w // 4, h // 4
    return [bytearray(w * h), bytearray(cw * ch), bytearray(cw * ch)]


def code_grid(planes, w, h):
    """Map stored luma bytes back to 6-bit code indices (-1 = untouched)."""
    inv = {value: idx for idx, value in enumerate(ULTI_LUMAS)}
    return [[inv.get(planes[0][y * w + x], -1) for x in range(w)] for y in range(h)]


def decode_packet(pkt, w, h):
    planes = new_planes(w, h)
    result = decode_frame(pkt, w, h, planes)
    return result, planes


def load_example(name):
    with open(os.path.join(EXAMPLES_DIR, name), "rb") as fh:
        return fh.read()


class BasicTests(unittest.TestCase):
    def test_eof_empty_frame(self):
        out = parse(pack(8, 8, [bytes([0x73])]))
        self.assertTrue(out["frames"][0]["ok"])
        self.assertEqual(out["frames"][0]["crc32"],
                         "%08x" % zlib.crc32(bytes(64 + 4 + 4)))

    def test_bad_magic(self):
        with self.assertRaises(UltiError):
            parse(b"NOTULTI!" + bytes(16))

    def test_bad_dimensions(self):
        with self.assertRaises(UltiError):
            parse(pack(12, 8, [b"\x73"]))
        with self.assertRaises(UltiError):
            parse(pack(8, 10, [b"\x73"]))

    def test_truncated_frame_table(self):
        data = b"ULTISEQ0" + struct.pack("<HHH", 8, 8, 3) + b"\x01\x00"
        with self.assertRaises(UltiError):
            parse(data)


class ExampleGoldenTests(unittest.TestCase):
    """The shipped OS/2 demo clips must decode to the corrected CRCs."""

    def test_os2_blocks_golden(self):
        out = parse(load_example("os2_blocks.ulti"))
        self.assertEqual((out["width"], out["height"]), (8, 8))
        self.assertEqual(len(out["frames"]), 2)
        self.assertTrue(all(f["ok"] for f in out["frames"]))
        self.assertEqual(out["frames"][0]["crc32"], "85bda3a6")
        self.assertEqual(out["frames"][1]["crc32"], "8fd43f9c")

    def test_os2_grad_golden(self):
        out = parse(load_example("os2_grad.ulti"))
        self.assertEqual((out["width"], out["height"]), (16, 8))
        self.assertEqual(len(out["frames"]), 1)
        self.assertTrue(out["frames"][0]["ok"])
        self.assertEqual(out["frames"][0]["crc32"], "e523ae56")


class QuadrantPlacementTests(unittest.TestCase):
    """os2_blocks frame 0: one 8x8 superblock, four code-1 solid 4x4
    sub-blocks carrying luma codes 8/20/36/52 in stream order.  The
    four quadrants must land in raster order TL, TR, BL, BR."""

    PACKET = bytes([0x55, 0xA3, 0x08, 0x14, 0x24, 0x34])

    def test_quadrant_luma_positions(self):
        _, planes = decode_packet(self.PACKET, 8, 8)
        grid = code_grid(planes, 8, 8)
        expected = [
            [8] * 4 + [20] * 4,
            [8] * 4 + [20] * 4,
            [8] * 4 + [20] * 4,
            [8] * 4 + [20] * 4,
            [36] * 4 + [52] * 4,
            [36] * 4 + [52] * 4,
            [36] * 4 + [52] * 4,
            [36] * 4 + [52] * 4,
        ]
        self.assertEqual(grid, expected)

    def test_quadrant_chroma_planes_not_swapped(self):
        _, planes = decode_packet(self.PACKET, 8, 8)
        # chroma byte 0xA3: high nibble 0xA -> plane 1 (U), low nibble
        # 0x3 -> plane 2 (V); the superblock broadcasts one chroma sample
        # per 4x4 sub-block (four entries in the 8x8 chroma plane).
        self.assertEqual(list(planes[1]), [ULTI_CHROMAS[0xA]] * 4)
        self.assertEqual(list(planes[2]), [ULTI_CHROMAS[0x3]] * 4)
        self.assertEqual(list(planes[1]), [0xA0] * 4)
        self.assertEqual(list(planes[2]), [0x73] * 4)


class ChromaPlaneTests(unittest.TestCase):
    def test_nibble_order_on_single_subblock(self):
        # 8x8 frame, header 0xC0 -> code 3 for sub-block i=0 (TL only),
        # normal header chroma 0x91 followed by a mask block.
        pkt = bytes([0xC0, 0x91, 0x5A, 0xC3, 0x06, 0x3A, 0x73])
        _, planes = decode_packet(pkt, 8, 8)
        # TL chroma sample index 0: high nibble 9 -> plane1, low nibble 1
        # -> plane2.
        self.assertEqual(planes[1][0], ULTI_CHROMAS[9])
        self.assertEqual(planes[2][0], ULTI_CHROMAS[1])
        self.assertEqual(planes[1][0], 0x99)
        self.assertEqual(planes[2][0], 0x67)
        # The other three chroma samples of the superblock are untouched.
        self.assertEqual(list(planes[1][1:]), [0, 0, 0])
        self.assertEqual(list(planes[2][1:]), [0, 0, 0])


class GradientAngleTests(unittest.TestCase):
    def test_angle_index_is_reversed(self):
        # y4 = [0,1,2,3], angle 0 must select the reflected row 7 of the
        # pattern table (the stream angle order runs opposite to the
        # table's row order).
        planes = new_planes(4, 4)
        _put_grad(planes, 4, 0, 0, [0, 1, 2, 3], 0x00, 0)
        codes = [3, 3, 2, 1, 3, 2, 1, 0, 3, 2, 1, 0, 2, 1, 0, 0]
        self.assertEqual(list(planes[0]), [ULTI_LUMAS[c] for c in codes])
        # The direct (un-reversed) row 0 layout must be different.
        direct = [ULTI_LUMAS[([0, 1, 2, 3] * 4)[i]] for i in range(16)]
        self.assertNotEqual(list(planes[0]), direct)

    def test_angle_one_uses_reflected_row_six(self):
        planes = new_planes(4, 4)
        _put_grad(planes, 4, 0, 0, [0, 1, 2, 3], 0x00, 1)
        pat = GRAD_PATTERNS[7 - 1]
        expected = [ULTI_LUMAS[[0, 1, 2, 3][idx]] for idx in pat]
        self.assertEqual(list(planes[0]), expected)

    def test_codebook_angle_block_end_to_end(self):
        # 8x8 frame: header 0x80 gives code 2 for the TL sub-block only.
        # chroma 0x00; be16 = angle nibble 0, codebook group 0 = [0,1,1,2].
        pkt = bytes([0x80, 0x00, 0x00, 0x00, 0x73])
        _, planes = decode_packet(pkt, 8, 8)
        grid = code_grid(planes, 8, 8)
        self.assertEqual(grid[0][:4], [2, 2, 1, 1])
        self.assertEqual(grid[1][:4], [2, 1, 1, 0])
        self.assertEqual(grid[2][:4], [2, 1, 1, 0])
        self.assertEqual(grid[3][:4], [1, 1, 0, 0])
        # The rest of the 8x8 luma plane was never written.
        self.assertTrue(all(v == -1 for row in grid[4:] for v in row))
        self.assertTrue(all(v == -1 for row in grid[:4] for v in row[4:]))


class MaskPatternTests(unittest.TestCase):
    def test_msb_first_bit_mapping(self):
        # f0 = 0x80 has only its MSB set.  With MSB-first packing that bit
        # drives the FIRST pixel of the group (block origin); the old
        # LSB-first mapping placed it at linear index 7 instead.
        planes = new_planes(4, 4)
        _put_pattern(planes, 4, 0, 0, 0x80, 0x00, 0, 1, 0x00)
        bright = [i for i, value in enumerate(planes[0]) if value == ULTI_LUMAS[1]]
        self.assertEqual(bright, [0])
        self.assertEqual(planes[0][0], ULTI_LUMAS[1])
        self.assertTrue(all(planes[0][i] == ULTI_LUMAS[0] for i in range(1, 16)))

    def test_full_masks_select_second_colour(self):
        planes = new_planes(4, 4)
        _put_pattern(planes, 4, 0, 0, 0xFF, 0xFF, 0, 58, 0x00)
        self.assertEqual(list(planes[0]), [ULTI_LUMAS[58]] * 16)

    def test_os2_blocks_mask_frame_grid_and_position(self):
        # os2_blocks frame 1: header 0xC0 -> code 3 at sub-block i=0, i.e.
        # the TL 4x4 of the 8x8 superblock; bytes 5A C3 are the two mask
        # bytes, 06/3A the dark/bright luma codes.  The frame buffer is
        # persistent across packets, so seed frame 0's quadrants first.
        planes = new_planes(8, 8)
        decode_frame(QuadrantPlacementTests.PACKET, 8, 8, planes)
        decode_frame(bytes([0xC0, 0x91, 0x5A, 0xC3, 0x06, 0x3A]), 8, 8, planes)
        grid = code_grid(planes, 8, 8)
        # TL 4x4 mask pattern (masks 0x5A/0xC3 are bit-symmetric so the
        # MSB/LSB order yields the same row-major bitmap here).
        self.assertEqual(grid[0][:4], [6, 58, 6, 58])
        self.assertEqual(grid[1][:4], [58, 6, 58, 6])
        self.assertEqual(grid[2][:4], [58, 58, 6, 6])
        self.assertEqual(grid[3][:4], [6, 6, 58, 58])
        # The untouched quadrants from frame 0 remain in place.
        self.assertEqual(grid[0][4:], [20] * 4)
        self.assertEqual(grid[4][:4], [36] * 4)
        self.assertEqual(grid[4][4:], [52] * 4)


class QuadrantTableTests(unittest.TestCase):
    def test_quad_pattern_is_four_2x2_quadrants(self):
        self.assertEqual(QUAD_PATTERN,
                         (0, 0, 1, 1, 0, 0, 1, 1,
                          2, 2, 3, 3, 2, 2, 3, 3))


class UniqueChromaOpcodeTests(unittest.TestCase):
    """0x71 marks exactly one following 8x8 superblock as carrying one
    chroma byte per 4x4 sub-block; the flag must not stay latched."""

    PACKET = bytes([
        0x71,
        0x55,                                   # SB0 header: four code-1
        0x12, 0x10,                             # SB0 sub0 chroma / y code
        0x34, 0x20,                             # SB0 sub1
        0x56, 0x30,                             # SB0 sub2
        0x78, 0x08,                             # SB0 sub3
        0x55, 0x9A,                             # SB1 normal header + chroma
        0x11, 0x22, 0x33, 0x02,                 # SB1 four solid y codes
        0x73,
    ])

    def test_second_superblock_not_desynced(self):
        result, planes = decode_packet(self.PACKET, 16, 8)
        self.assertTrue(result["ok"])
        grid = code_grid(planes, 16, 8)
        expected = [
            [16] * 4 + [32] * 4 + [17] * 4 + [34] * 4,
            [16] * 4 + [32] * 4 + [17] * 4 + [34] * 4,
            [16] * 4 + [32] * 4 + [17] * 4 + [34] * 4,
            [16] * 4 + [32] * 4 + [17] * 4 + [34] * 4,
            [48] * 4 + [8] * 4 + [51] * 4 + [2] * 4,
            [48] * 4 + [8] * 4 + [51] * 4 + [2] * 4,
            [48] * 4 + [8] * 4 + [51] * 4 + [2] * 4,
            [48] * 4 + [8] * 4 + [51] * 4 + [2] * 4,
        ]
        self.assertEqual(grid, expected)
        # Chroma plane order after the swap fix, indexed by 4x4 grid:
        # cidx = (y // 4) * 4 + (x // 4).
        self.assertEqual(list(planes[1]),
                         [0x67, 0x73, 0x99, 0x99, 0x80, 0x8D, 0x99, 0x99])
        self.assertEqual(list(planes[2]),
                         [0x6D, 0x7A, 0xA0, 0xA0, 0x86, 0x93, 0xA0, 0xA0])


class SkipOpcodeTests(unittest.TestCase):
    def test_mid_row_skip_lands_on_next_column(self):
        # 24x8 frame = 3 superblocks in one row.  Skip one from the origin
        # must place the following header at x=8 (not consume the header).
        pkt = bytes([0x74, 0x01, 0x55, 0x00, 0x10, 0x20, 0x30, 0x08, 0x73])
        result, planes = decode_packet(pkt, 24, 8)
        self.assertTrue(result["ok"])
        self.assertEqual(planes[0][0], 0)                    # skipped slot 0
        self.assertEqual(planes[0][0 * 24 + 8], ULTI_LUMAS[16])
        self.assertEqual(planes[0][0 * 24 + 12], ULTI_LUMAS[32])
        self.assertEqual(planes[0][4 * 24 + 8], ULTI_LUMAS[48])
        self.assertEqual(planes[0][4 * 24 + 12], ULTI_LUMAS[8])

    def test_large_cross_row_skip(self):
        # 32x16 frame = 4 columns x 2 rows = 8 superblocks.  Skipping 5
        # from the origin crosses a row boundary and lands at slot 5,
        # origin (x=8, y=8).
        pkt = bytes([0x74, 0x05, 0x55, 0x00, 0x10, 0x20, 0x30, 0x40, 0x73])
        result, planes = decode_packet(pkt, 32, 16)
        self.assertTrue(result["ok"])
        self.assertEqual(planes[0][0], 0)                    # slot 0 skipped
        self.assertEqual(planes[0][8 * 32 + 0], 0)          # slot 4 at (0,8)
        self.assertEqual(planes[0][8 * 32 + 8], ULTI_LUMAS[16])
        self.assertEqual(planes[0][8 * 32 + 12], ULTI_LUMAS[32])
        self.assertEqual(planes[0][12 * 32 + 8], ULTI_LUMAS[48])
        self.assertEqual(planes[0][12 * 32 + 12], ULTI_LUMAS[0])


class ModifierOpcodeTests(unittest.TestCase):
    def test_0x70_enables_24bit_raw_gradient(self):
        # Mirrors the tail of os2_grad.ulti: 70 01 selects the extended
        # packing; header 0x80 is code 2 for the TL sub-block; the header
        # chroma is 0x55 (symmetric nibbles) and the 24-bit word packs the
        # four anchors [10, 25, 40, 55].
        pkt = bytes([0x70, 0x01, 0x80, 0x55, 0x29, 0x9A, 0x37])
        result, planes = decode_packet(pkt, 8, 8)
        self.assertTrue(result["ok"])
        grid = code_grid(planes, 8, 8)
        # angle sentinel 16 normalises to 0, then the reversed lookup
        # selects reflected row 7.
        self.assertEqual(grid[0][:4], [55, 55, 40, 25])
        self.assertEqual(grid[1][:4], [55, 40, 25, 10])
        self.assertEqual(grid[2][:4], [55, 40, 25, 10])
        self.assertEqual(grid[3][:4], [40, 25, 10, 10])
        # chroma 0x55 has equal nibbles -> both planes get CHROMAS[5].
        self.assertEqual(planes[1][0], ULTI_CHROMAS[5])
        self.assertEqual(planes[2][0], ULTI_CHROMAS[5])


if __name__ == "__main__":
    unittest.main()
