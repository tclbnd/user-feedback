import pathlib, unittest
from miffkit.miff import parse, MiffError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"

TERM = b"\x0c\n:\x1a"


def miff(header_bytes, payload=b""):
    if isinstance(header_bytes, str):
        header_bytes = header_bytes.encode("latin-1") + TERM
    return header_bytes + payload


def header(**props):
    lines = ["id=ImageMagick"]
    for key, value in props.items():
        lines.append("%s=%s" % (key.rstrip("_").replace("_", "-"), value))
    return ("\n".join(lines) + "\n").encode("latin-1") + TERM


class MiffTests(unittest.TestCase):
    def test_direct_rgb(self):
        r = parse((EX / "direct_rgb.miff").read_bytes())
        self.assertEqual(r["width"], 8)
        self.assertEqual(r["height"], 4)
        self.assertEqual(r["scene_count"], 1)
        self.assertEqual(r["scenes"][0]["picture_crc32"], "f200be04")

    def test_bad_header(self):
        with self.assertRaises(MiffError):
            parse(b"NOT_MIFF_DATA_0000")

    def test_rle_pseudo_multi(self):
        r = parse((EX / "rle_pseudo_multi.miff").read_bytes())
        self.assertEqual(r["scene_count"], 2)

        pseudo, gray = r["scenes"]
        self.assertEqual((pseudo["width"], pseudo["height"]), (12, 4))
        self.assertEqual(pseudo["class"], "PseudoClass")
        self.assertEqual(pseudo["compression"], "RLE")
        self.assertEqual(pseudo["depth"], 8)
        self.assertTrue(pseudo["matte"])
        self.assertEqual(pseudo["pixels"], 48)
        self.assertEqual(pseudo["picture_crc32"], "e21d0c8f")
        self.assertEqual(pseudo["first_row"][0], [0, 255, 10, 255])

        self.assertEqual((gray["width"], gray["height"]), (8, 3))
        self.assertEqual(gray["class"], "DirectClass")
        self.assertEqual(gray["colorspace"], "Gray")
        self.assertEqual(gray["depth"], 16)
        self.assertEqual(gray["compression"], "RLE")
        self.assertEqual(gray["pixels"], 24)
        self.assertEqual(gray["picture_crc32"], "ecf4efd5")

    def test_braced_comment_and_value(self):
        data = miff(
            "id=ImageMagick\n"
            "{this is a comment : with colons}\n"
            "class=DirectClass  colorspace=sRGB\n"
            "columns=1  rows=1  depth=8\n"
            "comment={value with spaces and : colon}\n"
            "label={nested {braces} work}\n",
            bytes([1, 2, 3]),
        )
        r = parse(data)
        self.assertEqual(r["scene_count"], 1)
        self.assertEqual(r["first_row"], [[1, 2, 3, 255]])

    def test_rle_decompress(self):
        # Two pixels: (1,2,3)+(10,20,30), each repeated 3 times, then one pixel.
        payload = bytes([1, 2, 3, 2, 10, 20, 30, 2, 7, 8, 9, 0])
        data = miff(header(class_="DirectClass", colorspace="sRGB",
                           columns=7, rows=1, depth=8, compression="RLE"),
                    payload)
        r = parse(data)
        row = r["first_row"]
        self.assertEqual(row[0], [1, 2, 3, 255])
        self.assertEqual(row[2], [1, 2, 3, 255])
        self.assertEqual(row[3], [10, 20, 30, 255])
        self.assertEqual(row[6], [7, 8, 9, 255])

    def test_rle_overrun_rejected(self):
        # Run length byte says 4 pixels but the image only has 2.
        payload = bytes([1, 2, 3, 3, 1, 2, 3, 3])
        data = miff(header(class_="DirectClass", colorspace="sRGB",
                           columns=2, rows=1, depth=8, compression="RLE"),
                    payload)
        with self.assertRaises(MiffError):
            parse(data)

    def test_rle_truncated_rejected(self):
        payload = bytes([1, 2, 3])  # no run length byte
        data = miff(header(class_="DirectClass", colorspace="sRGB",
                           columns=1, rows=1, depth=8, compression="RLE"),
                    payload)
        with self.assertRaises(MiffError):
            parse(data)

    def test_truncated_pixels_rejected(self):
        data = miff(header(class_="DirectClass", colorspace="sRGB",
                           columns=2, rows=1, depth=8), bytes([1, 2, 3]))
        with self.assertRaises(MiffError):
            parse(data)

    def test_pseudo_large_palette_two_byte_index(self):
        colors = 300
        palette = bytearray()
        for i in range(colors):
            palette += bytes([i % 256, (i * 7) % 256, (i * 13) % 256])
        # 290 is > 255, so the index must be stored big-endian in two bytes.
        payload = bytes(palette) + bytes([0x01, 0x22])
        data = miff(header(class_="PseudoClass", colorspace="sRGB",
                           columns=1, rows=1, depth=8, colors=colors),
                    payload)
        r = parse(data)
        self.assertEqual(r["first_row"], [[
            290 % 256, (290 * 7) % 256, (290 * 13) % 256, 255]])

    def test_pseudo_palette_is_8bit_at_depth16(self):
        # MIFF colormap entries stay 8-bit RGB triples even for 16-bit images.
        palette = bytes([0x11, 0x22, 0x33, 0xAA, 0xBB, 0xCC])
        # depth 16 + matte: one-byte index, then a big-endian 16-bit alpha.
        data = miff(header(class_="PseudoClass", colorspace="sRGB",
                           columns=2, rows=1, depth=16, colors=2,
                           matte="True"),
                    palette + bytes([0, 0x12, 0x34, 1, 0xDE, 0xF0]))
        r = parse(data)
        self.assertEqual(r["first_row"], [[0x11, 0x22, 0x33, 0x12],
                                          [0xAA, 0xBB, 0xCC, 0xDE]])

    def test_pseudo_index_out_of_range(self):
        palette = bytes([0, 0, 0, 255, 255, 255])
        data = miff(header(class_="PseudoClass", colorspace="sRGB",
                           columns=1, rows=1, depth=8, colors=2),
                    palette + bytes([5]))
        with self.assertRaises(MiffError):
            parse(data)

    def test_direct_rgb_16bit_matte(self):
        # Depth 16 samples are big-endian and alpha follows BGR... RGB order.
        pixels = bytes([0x12, 0x34, 0x56, 0x78, 0x9A, 0xBC, 0xDE, 0xF0])
        data = miff(header(class_="DirectClass", colorspace="sRGB",
                           columns=1, rows=1, depth=16, matte="True"), pixels)
        r = parse(data)
        self.assertEqual(r["first_row"], [[0x12, 0x56, 0x9A, 0xDE]])
        self.assertTrue(r["scenes"][0]["matte"])

    def test_cmyk(self):
        # Pure cyan: C=255, M=Y=K=0 -> red 0, green/blue 255.
        data = miff(header(class_="DirectClass", colorspace="CMYK",
                           columns=2, rows=1, depth=8),
                    bytes([255, 0, 0, 0, 0, 255, 0, 0]))
        r = parse(data)
        self.assertEqual(r["first_row"][0], [0, 255, 255, 255])
        self.assertEqual(r["first_row"][1], [255, 0, 255, 255])

    def test_gray_8bit(self):
        data = miff(header(class_="DirectClass", colorspace="Gray",
                           columns=2, rows=1, depth=8), bytes([10, 200]))
        r = parse(data)
        self.assertEqual(r["first_row"], [[10, 10, 10, 255], [200, 200, 200, 255]])

    def test_multiple_scenes(self):
        first = header(class_="DirectClass", colorspace="sRGB",
                       columns=1, rows=1, depth=8) + bytes([1, 2, 3])
        second = header(class_="DirectClass", colorspace="Gray",
                        columns=1, rows=1, depth=8) + bytes([9])
        r = parse(first + second)
        self.assertEqual(r["scene_count"], 2)
        self.assertEqual(r["first_row"], [[1, 2, 3, 255]])
        self.assertEqual(r["scenes"][1]["first_row"], [[9, 9, 9, 255]])


if __name__ == "__main__":
    unittest.main()
