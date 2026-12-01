"""Unit tests for the PSXMDEC0 / MDEC decoder in ``mdeckit.mdec``."""

import json
import struct
import subprocess
import sys
import unittest
import zlib
from pathlib import Path

from mdeckit.mdec import (
    MDEC_QUANT,
    ZIGZAG,
    MdecError,
    _decode_frame,
    parse,
)

REPO = Path(__file__).resolve().parent.parent
EXAMPLES = REPO / "examples"


# ---------------------------------------------------------------------------
# Stream builders (encode logical MDEC halfwords exactly like the spec lays
# them out: top six bits field, low ten bits signed value, LE packing).
# ---------------------------------------------------------------------------

EOB = 0xFE00
FRAME_MAGIC = 0x3800


def hdr_word(blk_q, raw_dc):
    """Build a block-header word (quant field + signed 10-bit DC)."""
    return ((blk_q & 0x3F) << 10) | (raw_dc & 0x3FF)


def ac_word(run, level):
    """Build an AC coefficient word (run + signed 10-bit level)."""
    return ((run & 0x3F) << 10) | (level & 0x3FF)


def block(blk_q, dc, ac=()):
    """One complete block: header, AC words and the 0xFE00 EOB."""
    words = [hdr_word(blk_q, dc)]
    for run, level in ac:
        words.append(ac_word(run, level))
    words.append(EOB)
    return words


def zero_block():
    """A block with a zero DC word and immediate EOB (all coefficients 0)."""
    return block(0, 0)


def make_frame(width, height, version, blocks, qscale=8, reserved=0,
               extra_words=()):
    """Serialise a 12-byte frame header plus the given block words."""
    words = [word for blk in blocks for word in blk]
    words.extend(extra_words)
    payload = b"".join(struct.pack("<H", word & 0xFFFF) for word in words)
    header = struct.pack(
        "<HHHHHH", width, height, FRAME_MAGIC, qscale, version, reserved
    )
    return header + payload


def make_container(frames, flags=0, frame_count=None):
    """Wrap raw frame bytes (each already including its 12-byte header)."""
    count = len(frames) if frame_count is None else frame_count
    out = b"PSXMDEC0" + struct.pack("<HH", flags, count)
    for frame in frames:
        out += struct.pack("<I", len(frame)) + frame
    return out


def gray_rgb(width, height, value_at):
    """Build expected tight RGB24 bytes where R=G=B=gray."""
    out = bytearray()
    for y in range(height):
        for x in range(width):
            g = value_at(x, y)
            out += bytes((g, g, g))
    return bytes(out)


def pixel(rgb, width, x, y):
    i = (y * width + x) * 3
    return tuple(rgb[i:i + 3])


def decode_rgb(frame):
    return _decode_frame(frame)[5]


class TestMdec(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = EXAMPLES
        files = sorted(ex_dir.glob("*.mdec"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertGreater(res["frame_count"], 0)
            self.assertEqual(len(res["crc32"]), 8)
            self.assertRegex(res["crc32"], r"^[0-9a-f]{8}$")
            for frame in res["frames"]:
                self.assertRegex(frame["crc32"], r"^[0-9a-f]{8}$")
                self.assertGreater(frame["width"], 0)
                self.assertGreater(frame["height"], 0)

    def test_example_crc_regression(self):
        logo = parse((EXAMPLES / "logo_16x16.mdec").read_bytes())
        self.assertEqual(logo["frame_count"], 1)
        self.assertEqual(logo["frames"][0]["width"], 16)
        self.assertEqual(logo["frames"][0]["height"], 16)
        self.assertEqual(logo["frames"][0]["qscale"], 8)
        self.assertEqual(logo["frames"][0]["version"], 2)
        self.assertEqual(logo["frames"][0]["macroblocks"], 1)
        self.assertEqual(logo["frames"][0]["crc32"], "f825d745")
        self.assertEqual(logo["crc32"], "f825d745")

        column = parse((EXAMPLES / "column_32x32.mdec").read_bytes())
        self.assertEqual(column["frames"][0]["width"], 32)
        self.assertEqual(column["frames"][0]["height"], 32)
        self.assertEqual(column["frames"][0]["macroblocks"], 4)
        self.assertEqual(column["frames"][0]["crc32"], "c7f45401")
        self.assertEqual(column["crc32"], "c7f45401")

    def test_mdecinfo_cli(self):
        cli = REPO / "mdecinfo.py"
        paths = [str(EXAMPLES / "logo_16x16.mdec"),
                 str(EXAMPLES / "column_32x32.mdec")]
        proc = subprocess.run(
            [sys.executable, str(cli), *paths],
            capture_output=True, text=True, cwd=str(REPO),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(len(report), 2)
        for entry, path in zip(report, paths):
            self.assertNotIn("error", entry, entry)
            expected = parse(Path(path).read_bytes())
            self.assertEqual(entry["crc32"], expected["crc32"])
            self.assertEqual(entry["frames"][0]["crc32"],
                             expected["frames"][0]["crc32"])

    def test_reject_bad_magic(self):
        with self.assertRaises(MdecError):
            parse(b"BADMAGIC" + b"\x00" * 16)

    def test_bytearray_input(self):
        frame = make_frame(16, 16, 2, [zero_block()] * 6)
        data = make_container([frame])
        res = parse(bytearray(data))
        self.assertEqual(res["frame_count"], 1)


class TestSingleMacroblockPipeline(unittest.TestCase):
    def test_dc_quadrants_and_crc(self):
        # Cr/Cb neutral; the four Y blocks are DC-only with levels chosen so
        # that dequant DC (dc * MDEC_QUANT[0] == dc*2) IDCTs to exact grays.
        y_dc = [0, 32, 64, 96]  # -> Y samples 0, 8, 16, 24 -> yv 128..152
        blocks = [zero_block(), zero_block()] + [block(0, dc) for dc in y_dc]
        frame = make_frame(16, 16, 2, blocks)
        rgb = decode_rgb(frame)
        self.assertEqual(len(rgb), 16 * 16 * 3)

        def expected(x, y):
            quadrant = (1 if x >= 8 else 0) + (2 if y >= 8 else 0)
            return 128 + [0, 8, 16, 24][quadrant]

        for y in range(16):
            for x in range(16):
                self.assertEqual(pixel(rgb, 16, x, y),
                                 (expected(x, y),) * 3,
                                 "pixel (%d,%d)" % (x, y))

        data = make_container([frame])
        res = parse(data)
        want_crc = "%08x" % (zlib.crc32(gray_rgb(16, 16, expected)) & 0xFFFFFFFF)
        self.assertEqual(res["frames"][0]["crc32"], want_crc)
        self.assertEqual(res["crc32"], want_crc)
        self.assertEqual(res["frames"][0]["macroblocks"], 1)

    def test_chroma_first_block_order_and_matrix(self):
        # Cr block carries DC=64 -> Cr sample 16; Cb and Y are zero.
        blocks = [block(0, 64), zero_block(),
                  zero_block(), zero_block(), zero_block(), zero_block()]
        rgb = decode_rgb(make_frame(16, 16, 2, blocks))
        self.assertEqual(pixel(rgb, 16, 0, 0), (150, 117, 128))
        self.assertEqual(pixel(rgb, 16, 15, 15), (150, 117, 128))

        # Cb-only DC=64 -> Cb sample 16.
        blocks = [zero_block(), block(0, 64),
                  zero_block(), zero_block(), zero_block(), zero_block()]
        rgb = decode_rgb(make_frame(16, 16, 2, blocks))
        self.assertEqual(pixel(rgb, 16, 0, 0), (128, 123, 156))

    def test_zigzag_quantized_ac(self):
        # Y0: q=8, DC=0, one AC word run=1/level=8 -> scan k=2 maps through
        # ZIGZAG[2]=8 (raster F[1][0]); dequant = 8*MDEC_QUANT[8]*8/8 = 16.
        y0 = block(8, 0, ac=[(1, 8)])
        blocks = [zero_block(), zero_block(), y0,
                  zero_block(), zero_block(), zero_block()]
        rgb = decode_rgb(make_frame(16, 16, 2, blocks))
        expected_y = [3, 2, 2, 1, -1, -2, -2, -3]
        for y in range(8):
            self.assertEqual(pixel(rgb, 16, 0, y), (128 + expected_y[y],) * 3)
        # The coefficient is a vertical frequency, so every x column matches.
        for x in range(8):
            self.assertEqual(pixel(rgb, 16, x, 3), (129,) * 3)

    def test_unquantized_q0_bypasses_zigzag(self):
        # blk_q=0: run=1/level=10 -> k=2 stored directly at raster index 2
        # (F[0][2], horizontal frequency) with level*2 = 20.
        y0 = block(0, 0, ac=[(1, 10)])
        blocks = [zero_block(), zero_block(), y0,
                  zero_block(), zero_block(), zero_block()]
        rgb = decode_rgb(make_frame(16, 16, 2, blocks))
        expected_row = [3, 1, -1, -3, -3, -1, 1, 3]
        for x in range(8):
            self.assertEqual(pixel(rgb, 16, x, 0),
                             (128 + expected_row[x],) * 3)
        # Pure horizontal frequency -> constant down the rows.
        for y in range(8):
            self.assertEqual(pixel(rgb, 16, 0, y), (131,) * 3)

    def test_zigzag_table_and_quant_prefix(self):
        self.assertEqual(len(ZIGZAG), 64)
        self.assertEqual(len(set(ZIGZAG)), 64)
        self.assertEqual(ZIGZAG[0], 0)
        self.assertEqual(ZIGZAG[1], 1)
        self.assertEqual(ZIGZAG[2], 8)
        self.assertEqual(MDEC_QUANT[0], 2)
        self.assertEqual(MDEC_QUANT[:8],
                         (2, 16, 19, 22, 26, 27, 29, 34))


class TestMultiMacroblockLayout(unittest.TestCase):
    def _uniform_mb(self, y_dc):
        """Six blocks of one MB; chroma neutral, all four Y blocks share dc."""
        return [zero_block(), zero_block()] + [block(0, y_dc)] * 4

    def test_column_major_32x32(self):
        # mb_w=mb_h=2; storage order is (mx0,my0),(mx0,my1),(mx1,my0),
        # (mx1,my1) i.e. top-left, bottom-left, top-right, bottom-right.
        levels = [0, 40, 80, 120]  # -> uniform grays 128, 138, 148, 158
        blocks = []
        for dc in levels:
            blocks.extend(self._uniform_mb(dc))
        frame = make_frame(32, 32, 2, blocks)
        rgb = decode_rgb(frame)

        def expected(x, y):
            mx = 0 if x < 16 else 1
            my = 0 if y < 16 else 1
            slot = mx * 2 + my  # column-major storage index
            return 128 + [0, 10, 20, 30][slot]

        for x, y in ((0, 0), (15, 15), (0, 16), (15, 31),
                     (16, 0), (31, 15), (16, 16), (31, 31)):
            self.assertEqual(pixel(rgb, 32, x, y),
                             (expected(x, y),) * 3, "(%d,%d)" % (x, y))
        # Whole regions must be uniform (predictor/order placement check).
        for y in range(32):
            for x in range(32):
                self.assertEqual(pixel(rgb, 32, x, y),
                                 (expected(x, y),) * 3)

        res = parse(make_container([frame]))
        self.assertEqual(res["frames"][0]["macroblocks"], 4)
        want = "%08x" % (zlib.crc32(gray_rgb(32, 32, expected)) & 0xFFFFFFFF)
        self.assertEqual(res["frames"][0]["crc32"], want)

    def test_vertical_column_16x32_top_to_bottom(self):
        # mb_w=1, mb_h=2: the single column stores the top MB then bottom MB.
        blocks = self._uniform_mb(0) + self._uniform_mb(80)
        frame = make_frame(16, 32, 2, blocks)
        rgb = decode_rgb(frame)
        self.assertEqual(pixel(rgb, 16, 0, 0), (128, 128, 128))
        self.assertEqual(pixel(rgb, 16, 15, 15), (128, 128, 128))
        self.assertEqual(pixel(rgb, 16, 0, 16), (148, 148, 148))
        self.assertEqual(pixel(rgb, 16, 15, 31), (148, 148, 148))
        self.assertEqual(len(rgb), 16 * 32 * 3)

    def test_horizontal_row_48x16_left_to_right(self):
        # mb_w=3, mb_h=1: three MBs in a row, storage follows mx outer.
        blocks = []
        for dc in (0, 32, 64):  # grays 128, 136, 144
            blocks.extend(self._uniform_mb(dc))
        frame = make_frame(48, 16, 2, blocks)
        rgb = decode_rgb(frame)
        self.assertEqual(pixel(rgb, 48, 0, 0), (128, 128, 128))
        self.assertEqual(pixel(rgb, 48, 15, 8), (128, 128, 128))
        self.assertEqual(pixel(rgb, 48, 16, 0), (136, 136, 136))
        self.assertEqual(pixel(rgb, 48, 31, 15), (136, 136, 136))
        self.assertEqual(pixel(rgb, 48, 32, 0), (144, 144, 144))
        self.assertEqual(pixel(rgb, 48, 47, 15), (144, 144, 144))

    def test_crop_non_multiple_dimensions(self):
        # 20x12 needs a 2x1 MB grid (32x16 reconstructed plane); output must
        # be cropped to exactly 20*12*3 bytes with correct edge coordinates.
        blocks = self._uniform_mb(0) + self._uniform_mb(96)  # gray 128 / 152
        frame = make_frame(20, 12, 2, blocks)
        rgb = decode_rgb(frame)
        self.assertEqual(len(rgb), 20 * 12 * 3)
        # x 0..15 belong to MB mx=0 (gray 128); x 16..19 crop MB mx=1's
        # Y0 columns 0..3 (gray 152). Rows 0..7 are top Y blocks, rows 8..11
        # crop the first four rows of the bottom Y blocks -- same DC level.
        for y in range(12):
            for x in range(20):
                want_gray = 128 if x < 16 else 152
                self.assertEqual(pixel(rgb, 20, x, y),
                                 (want_gray, want_gray, want_gray))

    def test_chroma_subsampling_global_coordinates(self):
        # 17x17 crops a 2x2 MB grid; the chroma planes are 16x16 and pixel
        # (16,16) indexes chroma (8,8) without overflow.
        blocks = []
        for _ in range(4):
            blocks.append(block(0, 0, ))  # Cr
            blocks.append(block(0, 0))  # Cb
            blocks.extend(block(0, 0) for _ in range(4))  # Y0..Y3
        frame = make_frame(17, 17, 2, blocks)
        rgb = decode_rgb(frame)
        self.assertEqual(len(rgb), 17 * 17 * 3)
        self.assertEqual(pixel(rgb, 17, 16, 16), (128, 128, 128))


class TestVersionDCPrediction(unittest.TestCase):
    def _two_mb_y_stream(self):
        # 16x32 = one column of two MBs. Chroma is neutral. The Y0 block of
        # MB0 carries raw DC 20 and the Y0 of MB1 raw DC 40; all other Y
        # blocks carry raw DC 0. The same words are decoded as v2 and v3.
        mb0 = [zero_block(), zero_block(),
               block(0, 20), block(0, 0), block(0, 0), block(0, 0)]
        mb1 = [zero_block(), zero_block(),
               block(0, 40), block(0, 0), block(0, 0), block(0, 0)]
        return mb0 + mb1

    def test_version2_absolute_dc(self):
        frame = make_frame(16, 32, 2, self._two_mb_y_stream())
        rgb = decode_rgb(frame)
        # MB0: only Y0 (top-left 8x8) sees absolute dc=20 -> Y=5 -> 133.
        self.assertEqual(pixel(rgb, 16, 0, 0), (133, 133, 133))   # Y0
        self.assertEqual(pixel(rgb, 16, 8, 0), (128, 128, 128))   # Y1 raw 0
        self.assertEqual(pixel(rgb, 16, 0, 8), (128, 128, 128))   # Y2 raw 0
        self.assertEqual(pixel(rgb, 16, 8, 8), (128, 128, 128))   # Y3 raw 0
        # MB1: Y0 absolute dc=40 -> Y=10 -> 138; siblings raw 0.
        self.assertEqual(pixel(rgb, 16, 0, 16), (138, 138, 138))   # Y0
        self.assertEqual(pixel(rgb, 16, 8, 16), (128, 128, 128))   # Y1
        self.assertEqual(pixel(rgb, 16, 0, 24), (128, 128, 128))   # Y2
        self.assertEqual(pixel(rgb, 16, 8, 24), (128, 128, 128))   # Y3

    def test_version3_differential_dc(self):
        frame = make_frame(16, 32, 3, self._two_mb_y_stream())
        rgb = decode_rgb(frame)
        # Predictor starts at 0: MB0 Y0 delta 20 -> lastY=20; the raw-0
        # sibling Y blocks keep the predictor at 20 -> whole MB0 is gray 133.
        for y, x in ((0, 0), (0, 8), (8, 0), (8, 8), (15, 15)):
            self.assertEqual(pixel(rgb, 16, x, y), (133, 133, 133))
        # MB1 Y0 delta 40 accumulates onto 20 -> dc=60 -> Y=15 -> gray 143;
        # siblings inherit the accumulated predictor.
        for y, x in ((16, 0), (16, 8), (24, 0), (24, 8), (31, 15)):
            self.assertEqual(pixel(rgb, 16, x, y), (143, 143, 143))

        res = parse(make_container([frame]))
        expected = gray_rgb(16, 32, lambda x, y: 133 if y < 16 else 143)
        self.assertEqual(res["frames"][0]["crc32"],
                         "%08x" % (zlib.crc32(expected) & 0xFFFFFFFF))

    def test_version3_separate_component_predictors(self):
        # Cr/Cb/Y predictors are independent accumulators across MBs.
        blocks = []
        # MB0: Cr +10 (-> dc 10, Cr sample 2), Cb -8 (-> dc -8, Cb -2),
        # Y0 delta 0 keeps Y at 0.
        blocks += [block(0, 10), block(0, -8),
                   block(0, 0), block(0, 0), block(0, 0), block(0, 0)]
        # MB1: Cr +5 accumulates to 15 (Cr sample 4); Cb +2 to -6
        # (Cb sample -1 with floor rounding); Y stays 0.
        blocks += [block(0, 5), block(0, 2),
                   block(0, 0), block(0, 0), block(0, 0), block(0, 0)]
        frame = make_frame(16, 32, 3, blocks)
        rgb = decode_rgb(frame)
        # Top MB: Cr accumulates to 10 -> sample 2; Cb to -8 -> sample -2;
        # Y predictor stays 0 -> yv=128.
        self.assertEqual(pixel(rgb, 16, 0, 0), (131, 127, 124))
        self.assertEqual(pixel(rgb, 16, 15, 15), (131, 127, 124))
        # Bottom MB: Cr accumulates 10+5=15 -> sample 4; Cb -8+2=-6 ->
        # sample -1 (floor rounding of -1.5); Y still 0 -> yv=128.
        self.assertEqual(pixel(rgb, 16, 0, 16), (134, 125, 126))
        self.assertEqual(pixel(rgb, 16, 15, 31), (134, 125, 126))

    def test_two_frames_concatenated_crc(self):
        frame = make_frame(16, 16, 2, [zero_block()] * 6)
        rgb = decode_rgb(frame)
        data = make_container([frame, frame])
        res = parse(data)
        self.assertEqual(res["frame_count"], 2)
        self.assertEqual([f["index"] for f in res["frames"]], [0, 1])
        self.assertEqual(res["frames"][0]["crc32"],
                         "%08x" % (zlib.crc32(rgb) & 0xFFFFFFFF))
        whole = zlib.crc32(rgb) & 0xFFFFFFFF
        whole = zlib.crc32(rgb, whole) & 0xFFFFFFFF
        self.assertEqual(res["crc32"], "%08x" % whole)


class TestMalformedInput(unittest.TestCase):
    def _valid_frame(self, **kw):
        return make_frame(16, 16, 2, [zero_block()] * 6, **kw)

    def assertRaisesMdec(self, data):
        with self.assertRaises(MdecError):
            parse(data)

    def test_container_header_variants(self):
        self.assertRaisesMdec(b"")
        self.assertRaisesMdec(b"PSXMDEC")  # too short
        self.assertRaisesMdec(b"XXXXXXXX" + b"\x00" * 16)
        # non-zero flags
        self.assertRaisesMdec(b"PSXMDEC0" + struct.pack("<HH", 1, 1)
                              + struct.pack("<I", 0))
        # zero frame count
        self.assertRaisesMdec(b"PSXMDEC0" + struct.pack("<HH", 0, 0))
        # non-bytes input
        with self.assertRaises(MdecError):
            parse("PSXMDEC0")

    def test_length_prefix_truncation_and_overflow(self):
        # Header claims one frame but the length prefix itself is missing.
        self.assertRaisesMdec(b"PSXMDEC0" + struct.pack("<HH", 0, 1))
        # pkt_size extends beyond the buffer.
        frame = self._valid_frame()
        data = b"PSXMDEC0" + struct.pack("<HH", 0, 1) + struct.pack("<I", 999) + frame
        self.assertRaisesMdec(data)
        # pkt_size smaller than the 12-byte frame header.
        data = b"PSXMDEC0" + struct.pack("<HH", 0, 1) + struct.pack("<I", 4) + b"\x00" * 4
        self.assertRaisesMdec(data)

    def test_trailing_bytes_rejected(self):
        frame = self._valid_frame()
        good = make_container([frame])
        parse(good)  # sanity
        self.assertRaisesMdec(good + b"\x00")
        self.assertRaisesMdec(good + b"\xde\xad\xbe\xef")

    def test_two_frames_second_truncated(self):
        frame = self._valid_frame()
        data = make_container([frame])
        # Append a second frame-count slot by rebuilding header count.
        data = data[:8] + struct.pack("<H", 0) + struct.pack("<H", 2) + data[12:]
        self.assertRaisesMdec(data)

    def test_bad_frame_header_fields(self):
        base_blocks = [zero_block()] * 6
        cases = [
            {"width": 0, "height": 16},
            {"width": 16, "height": 0},
            {"qscale": 0},
            {"qscale": 64},
            {"version": 1},
            {"version": 4},
            {"reserved": 1},
        ]
        for overrides in cases:
            with self.subTest(overrides=overrides):
                width = overrides.get("width", 16)
                height = overrides.get("height", 16)
                frame = make_frame(
                    width, height,
                    overrides.get("version", 2),
                    base_blocks,
                    qscale=overrides.get("qscale", 8),
                    reserved=overrides.get("reserved", 0),
                )
                self.assertRaisesMdec(make_container([frame]))

        # Bad magic directly in the frame header.
        frame = self._valid_frame()
        bad_magic = frame[:4] + struct.pack("<H", 0x1234) + frame[6:]
        self.assertRaisesMdec(make_container([bad_magic]))

        # Truncated frame header (pkt_size 8).
        short_frame = b"\x10\x00\x10\x00\x00\x38\x08\x00"
        self.assertRaisesMdec(make_container([short_frame]))

    def test_odd_and_short_bitstream(self):
        # Odd payload length (3 bytes).
        frame = struct.pack("<HHHHHH", 16, 16, FRAME_MAGIC, 8, 2, 0) + b"\x00\x00\x00"
        self.assertRaisesMdec(make_container([frame]))
        # Even but far too short for the six blocks of one macroblock.
        frame = make_frame(16, 16, 2, [])  # no words at all -> empty payload
        self.assertRaisesMdec(make_container([frame]))
        frame = struct.pack("<HHHHHH", 16, 16, FRAME_MAGIC, 8, 2, 0) + b"\x00\x00"
        self.assertRaisesMdec(make_container([frame]))

    def test_block_start_eob_rejected(self):
        words = [EOB] + [0] * 11
        payload = b"".join(struct.pack("<H", w) for w in words)
        frame = struct.pack("<HHHHHH", 16, 16, FRAME_MAGIC, 8, 2, 0) + payload
        self.assertRaisesMdec(make_container([frame]))

    def test_ac_index_overflow(self):
        y0 = block(8, 0, ac=[(63, 0)])  # k = 64 -> overflow
        frames_blocks = [y0] + [zero_block()] * 5
        frame = make_frame(16, 16, 2, frames_blocks)
        self.assertRaisesMdec(make_container([frame]))

    def test_truncated_mid_block(self):
        # 12 words with no EOB anywhere: block 0 consumes them all and then
        # asks for another coefficient word.
        words = [hdr_word(0, 0)] + [ac_word(0, 0)] * 11
        payload = b"".join(struct.pack("<H", w) for w in words)
        frame = struct.pack("<HHHHHH", 16, 16, FRAME_MAGIC, 8, 2, 0) + payload
        self.assertRaisesMdec(make_container([frame]))

    def test_trailing_non_padding_words_rejected(self):
        frame_junk = make_frame(16, 16, 2, [zero_block()] * 6,
                                extra_words=[0x1234])
        self.assertRaisesMdec(make_container([frame_junk]))

        # 0xFE00 DMA padding after the final macroblock is allowed.
        frame_pad = make_frame(16, 16, 2, [zero_block()] * 6,
                               extra_words=[EOB, EOB])
        res = parse(make_container([frame_pad]))
        self.assertEqual(res["frame_count"], 1)

    def test_bad_version3_prediction_does_not_leak(self):
        # A malformed frame must raise MdecError rather than propagate
        # IndexError/struct.error through parse.
        frame = make_frame(16, 16, 3, [block(3, 100, ac=[(63, 1)])]
                           + [zero_block()] * 5)
        self.assertRaisesMdec(make_container([frame]))


if __name__ == "__main__":
    unittest.main()

