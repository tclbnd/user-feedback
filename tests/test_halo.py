import pathlib
import struct
import unittest

from halokit.halo import parse, HaloError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


def bundle(cut: bytes, pal: bytes = b"") -> bytes:
    return (
        b"HALO"
        + struct.pack("<I", len(cut))
        + cut
        + struct.pack("<I", len(pal))
        + pal
    )


def cut_file(width: int, height: int, rows) -> bytes:
    out = [struct.pack("<HHH", width, height, 0)]
    for row in rows:
        out.append(struct.pack("<H", len(row)))
        out.append(row)
    return b"".join(out)


def pal_file(entries, maxes=(63, 63, 63), max_index=None, declared_size=None):
    """Build a .pal block, inserting 512-byte page slack like Dr. Halo."""
    if max_index is None:
        max_index = len(entries) - 1
    body = bytearray()
    pos = 40
    for entry in entries:
        page_end = (pos // 512 + 1) * 512
        if pos + 6 > page_end:
            body.extend(b"\x00" * (page_end - pos))
            pos = page_end
        body.extend(struct.pack("<HHH", *entry))
        pos += 6
    size = 40 + len(body)
    header = (
        b"AH"
        + struct.pack("<HHH", 1, declared_size if declared_size is not None else size, 10)
        + b"\x00" * 4
        + struct.pack("<HHHH", max_index, *maxes)
        + b"UNITTEST".ljust(20, b"\x00")
    )
    assert len(header) == 40
    return header + bytes(body)


class HaloTests(unittest.TestCase):
    def test_gray(self):
        r = parse((EX / "gray_cut.halo").read_bytes())
        self.assertEqual(r["width"], 12)
        self.assertEqual(r["height"], 4)
        self.assertFalse(r["has_palette"])
        self.assertEqual(r["pixels"], 48)
        self.assertEqual(
            r["first_row"],
            [[v, v, v] for v in (0x00, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77)],
        )
        self.assertEqual(r["picture_crc32"], "c92fc731")

    def test_color_palette(self):
        r = parse((EX / "color_256pal.halo").read_bytes())
        self.assertEqual(r["width"], 16)
        self.assertEqual(r["height"], 8)
        self.assertTrue(r["has_palette"])
        self.assertEqual(r["pixels"], 128)
        self.assertEqual(
            r["first_row"],
            [[24, 186, 134]] * 5 + [[0, 0, 255], [109, 61, 97], [219, 121, 198]],
        )
        self.assertEqual(r["picture_crc32"], "52f7ecec")

    def test_bad_magic(self):
        with self.assertRaises(HaloError):
            parse(b"NOPE" + b"\x00" * 20)

    def test_truncated_container(self):
        with self.assertRaises(HaloError):
            parse(b"HALO")
        with self.assertRaises(HaloError):
            parse(b"HALO" + struct.pack("<I", 100) + b"\x00" * 4)

    def test_run_count_is_exact(self):
        # 0x83 encodes a run of exactly 3 pixels (not 3 + 1).
        data = bundle(cut_file(3, 1, [bytes([0x83, 0x07, 0x00])]))
        r = parse(data)
        self.assertEqual(r["first_row"], [[7, 7, 7]] * 3)

    def test_literal_then_terminator(self):
        # 0x00 terminates the line; trailing bytes in the line are skipped.
        data = bundle(cut_file(2, 1, [bytes([0x02, 0x0A, 0x0B, 0x00, 0xFF, 0xFF])]))
        r = parse(data)
        self.assertEqual(r["first_row"], [[10, 10, 10], [11, 11, 11]])

    def test_row_underflow_rejected(self):
        data = bundle(cut_file(3, 1, [bytes([0x02, 0x01, 0x02, 0x00])]))
        with self.assertRaises(HaloError):
            parse(data)

    def test_row_overflow_rejected(self):
        data = bundle(cut_file(2, 1, [bytes([0x83, 0x09, 0x00])]))
        with self.assertRaises(HaloError):
            parse(data)

    def test_truncated_packets_rejected(self):
        with self.assertRaises(HaloError):
            parse(bundle(cut_file(4, 1, [bytes([0x82])])))  # run missing value
        with self.assertRaises(HaloError):
            parse(bundle(cut_file(4, 1, [bytes([0x04, 0x01, 0x02])])))  # short literal

    def test_truncated_cut_line_rejected(self):
        cut = struct.pack("<HHH", 4, 2, 0) + struct.pack("<H", 3) + bytes([0x04, 0x01, 0x00])
        with self.assertRaises(HaloError):
            parse(bundle(cut))

    def test_palette_channel_normalization(self):
        pal = pal_file([(0, 0, 0), (63, 31, 15), (32, 16, 8)], maxes=(63, 31, 15))
        row = bytes([0x03, 0x00, 0x01, 0x02, 0x00])
        r = parse(bundle(cut_file(3, 1, [row]), pal))
        self.assertEqual(
            r["first_row"],
            [[0, 0, 0], [255, 255, 255], [130, 132, 136]],
        )

    def test_palette_page_alignment(self):
        # 256 entries force 512-byte page crossings inside the .pal data.
        pal = pal_file([(i, i, i) for i in range(256)], maxes=(255, 255, 255))
        row = bytes([0x03, 78, 200, 255, 0x00])
        r = parse(bundle(cut_file(3, 1, [row]), pal))
        self.assertTrue(r["has_palette"])
        self.assertEqual(r["first_row"], [[78, 78, 78], [200, 200, 200], [255, 255, 255]])

    def test_pal_header_validation(self):
        row = bytes([0x01, 0x00, 0x00])
        cut = cut_file(1, 1, [row])
        with self.assertRaises(HaloError):
            parse(bundle(cut, b"XX" + b"\x00" * 44))  # bad PAL magic
        with self.assertRaises(HaloError):
            parse(bundle(cut, b"AH" + b"\x00" * 10))  # truncated PAL header
        pal = pal_file([(0, 0, 0)], declared_size=999)  # size mismatch
        with self.assertRaises(HaloError):
            parse(bundle(cut, pal))
        pal = pal_file([(0, 0, 0)], maxes=(0, 63, 63))  # zero channel max
        with self.assertRaises(HaloError):
            parse(bundle(cut, pal))

    def test_pal_value_out_of_range(self):
        pal = pal_file([(64, 0, 0)], maxes=(63, 63, 63))
        with self.assertRaises(HaloError):
            parse(bundle(cut_file(1, 1, [bytes([0x01, 0x00, 0x00])]), pal))

    def test_pixel_index_out_of_palette(self):
        pal = pal_file([(0, 0, 0)])  # single-entry palette
        with self.assertRaises(HaloError):
            parse(bundle(cut_file(1, 1, [bytes([0x01, 0x05, 0x00])]), pal))


if __name__ == "__main__":
    unittest.main()

