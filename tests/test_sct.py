import struct
import unittest
import zlib
from pathlib import Path

from sctkit.sct import SctError, parse

EX_DIR = Path(__file__).resolve().parent.parent / "examples"
HEADER_SIZE = 2048


def build_sct(
    comment="UNIT_TEST",
    colorspace="rgb",
    width=4,
    height=3,
    phys_width=4.0,
    phys_height=3.0,
    units_code=0,
    units_text=None,
    planes=None,
    trailing=b"",
    truncate=0,
    magic=b"CT",
    separations=None,
    mask=None,
):
    """Build a well-formed Scitex CT byte stream matching sctkit's layout.

    The raster is written as scanline-interleaved channel planes: for each
    row (top to bottom) every channel contributes a contiguous ``width``
    byte row, in mask bit order.  ``planes`` is a list of channel planes,
    each a flat sequence of ``width * height`` samples in row order.
    """
    channel_count = {"gray": 1, "rgb": 3, "cmyk": 4}[colorspace]
    canonical_mask = {"gray": 0x0001, "rgb": 0x0007, "cmyk": 0x000F}[colorspace]
    sep = channel_count if separations is None else separations
    msk = canonical_mask if mask is None else mask

    buf = bytearray(HEADER_SIZE)
    buf[0:len(comment)] = comment.encode("latin-1")[:80]
    buf[80:82] = magic

    pb = 1024  # parameter block starts right after the 1024-byte control block
    struct.pack_into(">H", buf, pb + 0, sep)
    struct.pack_into(">H", buf, pb + 2, msk)
    # Four right-aligned ASCII fields: phys_height, phys_width, height, width.
    buf[pb + 4:pb + 18] = f"{phys_height:14.4f}".encode("ascii")
    buf[pb + 18:pb + 32] = f"{phys_width:14.4f}".encode("ascii")
    buf[pb + 32:pb + 44] = f"{height:12d}".encode("ascii")
    buf[pb + 44:pb + 56] = f"{width:12d}".encode("ascii")
    if units_text is not None:
        buf[pb + 56:pb + 56 + len(units_text)] = units_text
    else:
        struct.pack_into(">H", buf, pb + 56, units_code)

    if planes is None:
        planes = [
            [(c * 31 + y * 17 + x * 29) & 0xFF
             for y in range(height) for x in range(width)]
            for c in range(channel_count)
        ]

    raster = bytearray()
    for y in range(height):
        for c in range(channel_count):
            start = y * width
            raster.extend(bytes(planes[c][start:start + width]))

    data = bytes(buf) + bytes(raster) + trailing
    if truncate:
        data = data[: len(data) - truncate]
    return data


def crc32_hex(rgb: bytes) -> str:
    return f"{zlib.crc32(rgb) & 0xFFFFFFFF:08x}"


class TestSct(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.sct"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn("colorspace", res)
            self.assertEqual(len(res["picture_crc32"]), 8)
            self.assertEqual(res["picture_crc32"],
                             res["picture_crc32"].lower())

    def test_reject_bad_type(self):
        bad = bytearray(2048)
        bad[80:82] = b"LW"
        with self.assertRaises(SctError):
            parse(bytes(bad))


class TestExampleGoldenContract(unittest.TestCase):
    """Lock the decoded contract for the two shipped scan samples."""

    def test_scan_rgb(self):
        res = parse((EX_DIR / "scan_rgb.sct").read_bytes())
        self.assertEqual(res["comment"], "SCAN_RGB")
        self.assertEqual(res["units"], "mm")
        self.assertEqual(res["colorspace"], "rgb")
        self.assertEqual(res["separations"], 3)
        self.assertEqual(res["separations_mask"], 0x0007)
        self.assertEqual((res["width"], res["height"]), (10, 4))
        self.assertEqual(res["pixels"], 40)
        self.assertEqual((res["resolution_x"], res["resolution_y"]), (0.5, 0.8))
        # Row 0 is assembled from the first R/G/B channel bands.
        self.assertEqual(
            res["first_row"],
            [
                [15, 88, 161], [44, 117, 190], [73, 146, 219],
                [102, 175, 248], [131, 204, 21], [160, 233, 50],
                [189, 6, 79], [218, 35, 108],
            ],
        )
        self.assertEqual(res["picture_crc32"], "2c31a27b")

    def test_proof_cmyk(self):
        res = parse((EX_DIR / "proof_cmyk.sct").read_bytes())
        self.assertEqual(res["comment"], "PROOF_CMYK")
        self.assertEqual(res["units"], "mm")
        self.assertEqual(res["colorspace"], "cmyk")
        self.assertEqual(res["separations"], 4)
        self.assertEqual(res["separations_mask"], 0x000F)
        self.assertEqual((res["width"], res["height"]), (8, 6))
        self.assertEqual(res["pixels"], 48)
        self.assertEqual((res["resolution_x"], res["resolution_y"]), (0.5, 0.5))
        # Scitex inverted ink-density rule applied to the first scanline.
        self.assertEqual(
            res["first_row"],
            [
                [255, 240, 220], [213, 208, 194], [171, 176, 168],
                [129, 144, 142], [87, 112, 116], [45, 80, 90],
                [3, 48, 64], [0, 16, 38],
            ],
        )
        self.assertEqual(res["picture_crc32"], "5f1a6451")


class TestColorspaces(unittest.TestCase):
    def test_rgb_direct_mapping_and_crc(self):
        width, height = 3, 2
        planes = [
            [10, 20, 30, 40, 50, 60],          # R rows
            [100, 110, 120, 130, 140, 150],    # G rows
            [200, 210, 220, 230, 240, 250],    # B rows
        ]
        data = build_sct(colorspace="rgb", width=width, height=height,
                         phys_width=3.0, phys_height=2.0, planes=planes)
        res = parse(data)
        self.assertEqual(res["colorspace"], "rgb")
        self.assertEqual(res["separations"], 3)
        self.assertEqual(res["separations_mask"], 7)
        self.assertEqual(res["first_row"],
                         [[10, 100, 200], [20, 110, 210], [30, 120, 220]])
        expected_rgb = bytes([
            10, 100, 200, 20, 110, 210, 30, 120, 220,
            40, 130, 230, 50, 140, 240, 60, 150, 250,
        ])
        self.assertEqual(res["picture_crc32"], crc32_hex(expected_rgb))

    def test_gray_expanded_to_rgb(self):
        data = build_sct(colorspace="gray", width=4, height=1,
                         phys_width=4.0, phys_height=1.0,
                         planes=[[7, 8, 9, 10]])
        res = parse(data)
        self.assertEqual(res["colorspace"], "gray")
        self.assertEqual(res["separations"], 1)
        self.assertEqual(res["separations_mask"], 1)
        self.assertEqual(res["first_row"],
                         [[7, 7, 7], [8, 8, 8], [9, 9, 9], [10, 10, 10]])
        expected_rgb = bytes([7, 7, 7, 8, 8, 8, 9, 9, 9, 10, 10, 10])
        self.assertEqual(res["picture_crc32"], crc32_hex(expected_rgb))

    def test_cmyk_inverted_ink_density_corners(self):
        # 1x4 scanline; each channel plane holds four samples.
        planes = [
            [255, 0, 0, 0],    # C
            [255, 0, 0, 0],    # M
            [255, 0, 0, 0],    # Y
            [255, 0, 255, 0],  # K
        ]
        data = build_sct(colorspace="cmyk", width=4, height=1,
                         phys_width=4.0, phys_height=1.0, planes=planes)
        res = parse(data)
        self.assertEqual(res["colorspace"], "cmyk")
        self.assertEqual(res["separations"], 4)
        self.assertEqual(res["separations_mask"], 15)
        # raw 255 == no ink -> white; raw 0 == full ink -> black.
        self.assertEqual(
            res["first_row"],
            [[255, 255, 255], [0, 0, 0], [0, 0, 0], [0, 0, 0]],
        )

    def test_cmyk_known_mixture(self):
        # Single pixel: raw C=100,M=150,Y=200,K=50.
        # ink = (155,105,55,205); R=255-min(255,155+205)=0,
        # G=255-min(255,105+205)=0, B=255-min(255,55+205)=0.
        data = build_sct(colorspace="cmyk", width=1, height=1,
                         phys_width=1.0, phys_height=1.0,
                         planes=[[100], [150], [200], [50]])
        res = parse(data)
        self.assertEqual(res["first_row"], [[0, 0, 0]])

    def test_first_row_capped_at_eight_pixels(self):
        data = build_sct(colorspace="gray", width=12, height=1,
                         phys_width=12.0, phys_height=1.0,
                         planes=[list(range(12))])
        res = parse(data)
        self.assertEqual(len(res["first_row"]), 8)
        self.assertEqual(res["first_row"][0], [0, 0, 0])
        self.assertEqual(res["first_row"][7], [7, 7, 7])


class TestMetadata(unittest.TestCase):
    def test_units_binary_code_inch(self):
        data = build_sct(colorspace="gray", width=1, height=1,
                         phys_width=1.0, phys_height=1.0,
                         planes=[[128]], units_code=1)
        self.assertEqual(parse(data)["units"], "inch")

    def test_units_ascii_tokens(self):
        for token, expected in ((b"inch", "inch"), (b"mm", "mm"),
                                (b"INCH", "inch"), (b"  mm  ", "mm")):
            data = build_sct(colorspace="gray", width=1, height=1,
                             phys_width=1.0, phys_height=1.0,
                             planes=[[1]], units_text=token)
            self.assertEqual(parse(data)["units"], expected, token)

    def test_resolution_rounds_to_four_decimals(self):
        data = build_sct(colorspace="rgb", width=3, height=7,
                         phys_width=2.0, phys_height=11.0)
        res = parse(data)
        self.assertEqual(res["resolution_x"], round(3 / 2, 4))
        self.assertEqual(res["resolution_y"], round(7 / 11, 4))

    def test_comment_trimmed_and_null_stripped(self):
        buf = bytearray(build_sct(comment="  JOB  "))
        # Inject an embedded NUL plus trailing text inside the 80-byte field.
        buf[0:19] = b"JOB\x00REST_OF_COMMENT"
        res = parse(bytes(buf))
        self.assertEqual(res["comment"], "JOB")


class TestErrorsAndBoundaries(unittest.TestCase):
    def test_header_shorter_than_2048(self):
        with self.assertRaises(SctError):
            parse(b"\x00" * 2047)
        with self.assertRaises(SctError):
            parse(b"")

    def test_non_ct_file_type(self):
        bad = bytearray(build_sct())
        bad[80:82] = b"LW"
        with self.assertRaises(SctError):
            parse(bytes(bad))

    def test_non_bytes_input(self):
        with self.assertRaises(SctError):
            parse("not bytes")  # type: ignore[arg-type]

    def test_unsupported_separation_count(self):
        data = build_sct(colorspace="rgb", separations=2, mask=0x0003)
        with self.assertRaises(SctError):
            parse(data)

    def test_mask_count_mismatches(self):
        with self.assertRaises(SctError):
            parse(build_sct(colorspace="rgb", mask=0x000F))
        with self.assertRaises(SctError):
            parse(build_sct(colorspace="cmyk", mask=0x0007))
        with self.assertRaises(SctError):
            parse(build_sct(colorspace="gray", mask=0x0002))
        with self.assertRaises(SctError):
            parse(build_sct(colorspace="rgb", separations=3, mask=0x0000))

    def test_invalid_units(self):
        with self.assertRaises(SctError):
            parse(build_sct(colorspace="gray", width=1, height=1,
                            planes=[[1]], units_code=9))
        with self.assertRaises(SctError):
            parse(build_sct(colorspace="gray", width=1, height=1,
                            planes=[[1]], units_text=b"cm"))

    def test_non_positive_dimensions(self):
        with self.assertRaises(SctError):
            parse(build_sct(width=0, height=2))
        with self.assertRaises(SctError):
            parse(build_sct(width=2, height=0))
        with self.assertRaises(SctError):
            parse(build_sct(phys_width=0.0, phys_height=2.0))

    def test_malformed_ascii_dimensions(self):
        data = bytearray(build_sct(width=4, height=2))
        pb = 1024
        data[pb + 44:pb + 56] = b"abcd        "
        with self.assertRaises(SctError):
            parse(bytes(data))

    def test_truncated_raster_raises(self):
        full = build_sct(colorspace="rgb", width=4, height=3)
        # Remove a handful of raster bytes.
        with self.assertRaises(SctError):
            parse(full[:-5])
        # Header intact but no raster at all.
        with self.assertRaises(SctError):
            parse(full[:HEADER_SIZE])

    def test_trailing_sector_padding_tolerated(self):
        base = build_sct(colorspace="rgb", width=3, height=2)
        padded = build_sct(colorspace="rgb", width=3, height=2,
                           trailing=b"\x00" * 512)
        r_base = parse(base)
        r_padded = parse(padded)
        self.assertEqual(r_padded["picture_crc32"], r_base["picture_crc32"])
        self.assertEqual(r_padded["first_row"], r_base["first_row"])

    def test_bytearray_input_accepted(self):
        data = bytearray(build_sct(colorspace="gray", width=2, height=1,
                                   phys_width=2.0, phys_height=1.0,
                                   planes=[[1, 2]]))
        res = parse(data)
        self.assertEqual(res["first_row"], [[1, 1, 1], [2, 2, 2]])


if __name__ == "__main__":
    unittest.main()
