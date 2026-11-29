import pathlib
import struct
import unittest
import zlib

from dcmkit.dcm import parse, DcmError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"

TS_EXPLICIT_LE = "1.2.840.10008.1.2.1"
TS_IMPLICIT_LE = "1.2.840.10008.1.2"
TS_EXPLICIT_BE = "1.2.840.10008.1.2.2"

# (group, element) tags exercised by the synthetic builders.
T_TRANSFER = (0x0002, 0x0010)
T_META_LEN = (0x0002, 0x0000)
T_PHOTO = (0x0028, 0x0004)
T_SPP = (0x0028, 0x0002)
T_ROWS = (0x0028, 0x0010)
T_COLS = (0x0028, 0x0011)
T_BITS_ALLOC = (0x0028, 0x0100)
T_BITS_STORED = (0x0028, 0x0101)
T_HIGH_BIT = (0x0028, 0x0102)
T_PIXREP = (0x0028, 0x0103)
T_PLANAR = (0x0028, 0x0006)
T_WC = (0x0028, 0x1050)
T_WW = (0x0028, 0x1051)
T_INTERCEPT = (0x0028, 0x1052)
T_SLOPE = (0x0028, 0x1053)
T_PIXELS = (0x7FE0, 0x0010)
T_SQ_A = (0x0008, 0x1115)   # Referenced Series Sequence
T_SQ_B = (0x0028, 0x3010)   # VOI LUT Sequence
T_ITEM = (0xFFFE, 0xE000)
T_ITEM_DELIM = (0xFFFE, 0xE00D)
T_SEQ_DELIM = (0xFFFE, 0xE0DD)


def _tag_bytes(tag, big):
    return struct.pack(">HH" if big else "<HH", *tag)


def _element(tag, vr, value, big, implicit):
    head = _tag_bytes(tag, big)
    if implicit:
        return head + struct.pack(">I" if big else "<I", len(value)) + value
    if vr in ("OB", "OW", "SQ", "UN"):
        return head + vr.encode() + b"\x00\x00" + struct.pack(">I" if big else "<I", len(value)) + value
    return head + vr.encode() + struct.pack(">H" if big else "<H", len(value)) + value


def _sq_undefined(tag, items, big, implicit):
    out = _tag_bytes(tag, big)
    if implicit:
        out += struct.pack(">I" if big else "<I", 0xFFFFFFFF)
    else:
        out += b"SQ\x00\x00" + struct.pack(">I" if big else "<I", 0xFFFFFFFF)
    for item in items:
        out += _tag_bytes(T_ITEM, big) + struct.pack(">I" if big else "<I", 0xFFFFFFFF)
        out += item
        out += _tag_bytes(T_ITEM_DELIM, big) + struct.pack(">I" if big else "<I", 0)
    out += _tag_bytes(T_SEQ_DELIM, big) + struct.pack(">I" if big else "<I", 0)
    return out


def _sq_defined(tag, items, big, implicit):
    body = b""
    for item in items:
        body += _tag_bytes(T_ITEM, big) + struct.pack(">I" if big else "<I", len(item)) + item
    return _element(tag, "SQ", body, big, implicit)


def build_dcm(elements, ts, pixel_vr="OW"):
    """Assemble a Part 10 file from already-encoded main-dataset elements."""
    big = ts == TS_EXPLICIT_BE
    implicit = ts == TS_IMPLICIT_LE
    meta_body = _element(T_TRANSFER, "UI", ts.encode() + b"\x00", False, False)
    meta = _element(T_META_LEN, "UL", struct.pack("<I", len(meta_body)), False, False) + meta_body
    # Pixel data element (last element expected by the tests).
    return b"\x00" * 128 + b"DICM" + meta + b"".join(elements), big, implicit


def us(tag, value, big):
    return _element(tag, "US", struct.pack(">H" if big else "<H", value), big, False)


def ds(tag, text, big):
    return _element(tag, "DS", text.encode(), big, False)


def cs(tag, text, big):
    return _element(tag, "CS", text.encode(), big, False)


def image_elements(values, big, implicit, pixel_vr="OW"):
    """Standard grayscale/RGB descriptor set; ``values`` supplies the numbers."""
    e = [
        _element(T_SPP, "US", struct.pack(">H" if big else "<H", values["spp"]), big, implicit),
        cs(T_PHOTO, values["photo"], big) if not implicit
        else _element(T_PHOTO, "CS", values["photo"].encode(), big, True),
        us(T_ROWS, values["rows"], big) if not implicit
        else _element(T_ROWS, "US", struct.pack(">H" if big else "<H", values["rows"]), big, True),
        _element(T_COLS, "US", struct.pack(">H" if big else "<H", values["cols"]), big, implicit),
        _element(T_BITS_ALLOC, "US", struct.pack(">H" if big else "<H", values["ba"]), big, implicit),
        _element(T_BITS_STORED, "US", struct.pack(">H" if big else "<H", values["bs"]), big, implicit),
        _element(T_HIGH_BIT, "US", struct.pack(">H" if big else "<H", values["hb"]), big, implicit),
        _element(T_PIXREP, "US", struct.pack(">H" if big else "<H", values["pr"]), big, implicit),
    ]
    if values.get("planar") is not None:
        e.append(_element(T_PLANAR, "US", struct.pack(">H" if big else "<H", values["planar"]), big, implicit))
    if values.get("wc") is not None:
        e.append(ds(T_WC, values["wc"], big) if not implicit
                 else _element(T_WC, "DS", values["wc"].encode(), big, True))
    if values.get("ww") is not None:
        e.append(ds(T_WW, values["ww"], big) if not implicit
                 else _element(T_WW, "DS", values["ww"].encode(), big, True))
    if values.get("intercept") is not None:
        e.append(_element(T_INTERCEPT, "DS", values["intercept"].encode(), big, implicit))
    if values.get("slope") is not None:
        e.append(_element(T_SLOPE, "DS", values["slope"].encode(), big, implicit))
    e.append(_element(T_PIXELS, pixel_vr, values["pixels"], big, implicit))
    return e


def gray_desc(rows, cols, pixels, ba=8, bs=8, hb=7, pr=0,
              photo="MONOCHROME2", wc=None, ww=None, intercept=None, slope=None):
    return {
        "spp": 1, "rows": rows, "cols": cols, "ba": ba, "bs": bs, "hb": hb,
        "pr": pr, "photo": photo, "planar": None, "wc": wc, "ww": ww,
        "intercept": intercept, "slope": slope, "pixels": pixels,
    }


class ExampleTests(unittest.TestCase):
    def test_examples(self):
        r = parse((EX / "ct_window_le.dcm").read_bytes())
        self.assertEqual(r["width"], 10)
        self.assertEqual(r["height"], 6)
        self.assertEqual(r["photometric"], "MONOCHROME2")
        self.assertEqual(r["transfer_syntax"], TS_EXPLICIT_LE)
        self.assertEqual((r["bits_allocated"], r["bits_stored"]), (16, 12))
        self.assertTrue(r["signed"])
        self.assertEqual(r["sequences"], 1)
        self.assertEqual(r["pixels"], 60)
        # Rows 0..2 rescale below the window lower bound (-160): row 0 black.
        self.assertEqual(r["first_row"], [[0, 0, 0]] * 8)
        self.assertEqual(r["picture_crc32"], "16017a64")

    def test_ct_window_math_independent(self):
        # Re-derive the whole RGB24 frame with an independent implementation
        # and require byte-for-byte agreement with the decoder.
        raw = (EX / "ct_window_le.dcm").read_bytes()
        words = struct.unpack("<60h", raw[-120:])
        stored = [
            (w & 0x0FFF) - (4096 if (w & 0x0FFF) >= 2048 else 0)
            for w in words
        ]
        modality = [v * 1.0 - 1024.0 for v in stored]
        center, width = 40.0, 400.0
        cmh, denom = center - 0.5, width - 1
        lower, upper = cmh - denom / 2.0, cmh + denom / 2.0
        gray = []
        for v in modality:
            if v <= lower:
                y = 0
            elif v > upper:
                y = 255
            else:
                y = int((((v - cmh) / denom) + 0.5) * 255.0 + 0.5)
            gray.append(y)
        rgb24 = b"".join(bytes([g, g, g]) for g in gray)
        # The ramp stays below the window for rows 0..2, enters on row 3 and
        # saturates at white across the last seven samples of row 5.
        self.assertEqual(gray[0:30], [0] * 30)
        self.assertEqual(gray[-7:], [255] * 7)
        self.assertEqual(gray[40], 36)  # first sample of row 4
        r = parse(raw)
        self.assertEqual(
            r["picture_crc32"],
            "{:08x}".format(zlib.crc32(rgb24) & 0xFFFFFFFF),
        )

    def test_rgb_planar_big_endian(self):
        r = parse((EX / "rgb_planar_be.dcm").read_bytes())
        self.assertEqual((r["width"], r["height"]), (8, 5))
        self.assertEqual(r["transfer_syntax"], TS_EXPLICIT_BE)
        self.assertEqual(r["photometric"], "RGB")
        self.assertEqual(r["signed"], False)
        self.assertEqual(r["pixels"], 40)
        # Planar RGB: 8 columns -> row 0 is the first 8 bytes of each plane.
        self.assertEqual(
            r["first_row"],
            [[0x00, 0x32, 0xf0], [0x11, 0x4f, 0xe5], [0x22, 0x6c, 0xda],
             [0x33, 0x89, 0xcf], [0x44, 0xa6, 0xc4], [0x55, 0xc3, 0xb9],
             [0x66, 0xe0, 0xae], [0x77, 0xfd, 0xa3]],
        )
        self.assertEqual(r["picture_crc32"], "f62192df")

    def test_bad_magic(self):
        with self.assertRaises(DcmError):
            parse(b"\x00" * 132)

    def test_truncated(self):
        with self.assertRaises(DcmError):
            parse(b"\x00" * 10)
        good = (EX / "ct_window_le.dcm").read_bytes()
        with self.assertRaises(DcmError):
            parse(good[:-5])


class TransferSyntaxTests(unittest.TestCase):
    def _gray_file(self, ts):
        big = ts == TS_EXPLICIT_BE
        implicit = ts == TS_IMPLICIT_LE
        pixels = bytes([0, 64, 128, 255, 32, 192, 100, 200])
        desc = gray_desc(2, 4, pixels, wc="128", ww="256")
        data, _, _ = build_dcm(image_elements(desc, big, implicit), ts)
        return data

    def test_three_transfer_syntaxes_identical(self):
        results = [parse(self._gray_file(ts)) for ts in
                   (TS_EXPLICIT_LE, TS_IMPLICIT_LE, TS_EXPLICIT_BE)]
        base = results[0]
        for r in results[1:]:
            self.assertEqual(r["picture_crc32"], base["picture_crc32"])
            self.assertEqual(r["first_row"], base["first_row"])
        # Window center 128, width 256: endpoints map to 0 and 255.
        self.assertEqual(base["first_row"][0], [0, 0, 0])
        self.assertEqual(base["first_row"][3], [255, 255, 255])
        # PS3.3 linear: ((128 - 127.5)/255 + 0.5) * 255 = 128.0
        self.assertEqual(base["first_row"][2], [128, 128, 128])


class BitFieldTests(unittest.TestCase):
    def _pack_left_aligned(self, value, big):
        # 12 bits stored, HighBit 15: the stored field is shifted to the
        # top of the 16-bit container, so the decoder must shift right 4.
        return struct.pack(">h" if big else "<h", value << 4)

    def test_signed_12bit_extraction_all_syntaxes(self):
        crcs = set()
        stored = [0, 2047, -1, -2048]
        # No window: linear scale over the full signed 12-bit range [-2048,2047].
        expected = [128, 255, 127, 0]
        for ts, big, implicit in (
            (TS_EXPLICIT_LE, False, False),
            (TS_IMPLICIT_LE, False, True),
            (TS_EXPLICIT_BE, True, False),
        ):
            pixels = b"".join(self._pack_left_aligned(v, big) for v in stored)
            desc = gray_desc(1, 4, pixels, ba=16, bs=12, hb=15, pr=1)
            data, _, _ = build_dcm(image_elements(desc, big, implicit), ts)
            r = parse(data)
            crcs.add(r["picture_crc32"])
            vals = [trip[0] for trip in r["first_row"]]
            self.assertEqual(vals, expected)
        self.assertEqual(len(crcs), 1)

    def test_right_shifted_bitfield(self):
        # BitsStored 10, HighBit 9 -> shift 0; values sit in the low bits.
        big = False
        pixels = struct.pack("<6H", 0, 511, 512, 1023, 256, 1)
        desc = gray_desc(2, 3, pixels, ba=16, bs=10, hb=9, pr=0)
        data, _, _ = build_dcm(image_elements(desc, big, False), TS_EXPLICIT_LE)
        r = parse(data)
        # Unsigned 10-bit range [0,1023] scaled over 0..255.
        flat = [c for trip in r["first_row"] for c in trip]
        self.assertEqual(flat[0:3], [0, 0, 0])             # 0
        self.assertEqual(flat[3:6], [127, 127, 127])       # 511 -> 127.25 ->127
        self.assertEqual(flat[6:9], [128, 128, 128])       # 512 -> 127.5 -> 128

    def test_eight_bit_signed_full_range(self):
        # PixelRepresentation=1 with 8-bit allocated: [-128,127] -> [0,255].
        big = False
        pixels = bytes([0, 127, 128, 255])  # signed: 0, 127, -128, -1
        desc = gray_desc(1, 4, pixels, ba=8, bs=8, hb=7, pr=1)
        data, _, _ = build_dcm(image_elements(desc, big, False), TS_EXPLICIT_LE)
        r = parse(data)
        vals = [trip[0] for trip in r["first_row"]]
        self.assertEqual(vals, [128, 255, 0, 127])


class EncapsulatedTests(unittest.TestCase):
    def test_undefined_length_pixel_fragments_implicit_le(self):
        big = False
        pixels = bytes([10, 20, 30, 40])
        desc = gray_desc(2, 2, pixels, wc="100", ww="200")
        elems = image_elements(desc, big, True)
        # Replace the fixed-length PixelData with an encapsulated encoding:
        # item header + fragment + sequence delimiter, implicit VR.
        fragment = (
            _tag_bytes(T_ITEM, big) + struct.pack("<I", len(pixels)) + pixels
            + _tag_bytes(T_SEQ_DELIM, big) + struct.pack("<I", 0)
        )
        elems[-1] = _tag_bytes(T_PIXELS, big) + struct.pack("<I", 0xFFFFFFFF) + fragment
        data, _, _ = build_dcm(elems, TS_IMPLICIT_LE)
        r = parse(data)
        # Window c=100, w=200: y = ((x-99.5)/199 + 0.5)*255 for in-range x.
        vals = [trip[0] for trip in r["first_row"]]
        self.assertEqual(vals, [13, 26])


class WindowTests(unittest.TestCase):
    def test_window_width_one_is_binary(self):
        big = False
        pixels = bytes([40, 49, 50, 51, 60])
        desc = gray_desc(1, 5, pixels, wc="50", ww="1")
        data, _, _ = build_dcm(image_elements(desc, big, False), TS_EXPLICIT_LE)
        r = parse(data)
        vals = [trip[0] for trip in r["first_row"]]
        self.assertEqual(vals, [0, 0, 255, 255, 255])

    def test_multi_value_window_takes_first(self):
        big = False
        pixels = bytes([0, 64, 128, 255])
        desc = gray_desc(1, 4, pixels, wc="128\\200", ww="256\\10")
        data, _, _ = build_dcm(image_elements(desc, big, False), TS_EXPLICIT_LE)
        r = parse(data)
        self.assertEqual(r["first_row"][0], [0, 0, 0])
        self.assertEqual(r["first_row"][3], [255, 255, 255])
        self.assertEqual(r["first_row"][2], [128, 128, 128])

    def test_rescale_slope_intercept(self):
        big = False
        pixels = bytes([0, 50, 100, 200])
        # modality = 2*x - 100 -> [-100, 0, 100, 300]; window c=100, w=200
        # lower=0.5, upper=199.5: -100->0, 0->0, 100->128, 300->255
        desc = gray_desc(1, 4, pixels, wc="100", ww="200",
                         intercept="-100", slope="2")
        data, _, _ = build_dcm(image_elements(desc, big, False), TS_EXPLICIT_LE)
        r = parse(data)
        vals = [trip[0] for trip in r["first_row"]]
        self.assertEqual(vals, [0, 0, 128, 255])

    def test_monochrome1_inverts(self):
        big = False
        pixels = bytes([0, 64, 128, 255])
        desc = gray_desc(1, 4, pixels, photo="MONOCHROME1", wc="128", ww="256")
        data, _, _ = build_dcm(image_elements(desc, big, False), TS_EXPLICIT_LE)
        r = parse(data)
        vals = [trip[0] for trip in r["first_row"]]
        # MONOCHROME2 mapping would be [0, 64, 128, 255]; inverted here.
        self.assertEqual(vals, [255, 191, 127, 0])


class RgbTests(unittest.TestCase):
    def _rgb_desc(self, pixels, planar, big):
        return {
            "spp": 3, "rows": 2, "cols": 2, "ba": 8, "bs": 8, "hb": 7,
            "pr": 0, "photo": "RGB", "planar": planar,
            "wc": None, "ww": None, "intercept": None, "slope": None,
            "pixels": pixels,
        }

    def test_planar_vs_interleaved(self):
        r0, g0, b0 = 10, 20, 30
        r1, g1, b1 = 40, 50, 60
        r2, g2, b2 = 70, 80, 90
        r3, g3, b3 = 100, 110, 120
        interleaved = bytes([r0, g0, b0, r1, g1, b1, r2, g2, b2, r3, g3, b3])
        planar = bytes([r0, r1, r2, r3, g0, g1, g2, g3, b0, b1, b2, b3])
        d1, big, _ = build_dcm(
            image_elements(self._rgb_desc(interleaved, 0, False), False, False),
            TS_EXPLICIT_LE)
        d2, _, _ = build_dcm(
            image_elements(self._rgb_desc(planar, 1, False), False, False),
            TS_EXPLICIT_LE)
        r_inter = parse(d1)
        r_plan = parse(d2)
        self.assertEqual(r_inter["picture_crc32"], r_plan["picture_crc32"])
        self.assertEqual(r_inter["first_row"], [[r0, g0, b0], [r1, g1, b1]])
        self.assertEqual(r_plan["first_row"], [[r0, g0, b0], [r1, g1, b1]])

    def test_planar_rgb_big_endian(self):
        # Same payload under Explicit BE must decode identically.
        r0, g0, b0 = 10, 20, 30
        r1, g1, b1 = 40, 50, 60
        r2, g2, b2 = 70, 80, 90
        r3, g3, b3 = 100, 110, 120
        planar = bytes([r0, r1, r2, r3, g0, g1, g2, g3, b0, b1, b2, b3])
        data, big, _ = build_dcm(
            image_elements(self._rgb_desc(planar, 1, True), True, False),
            TS_EXPLICIT_BE)
        r = parse(data)
        self.assertEqual(r["first_row"], [[r0, g0, b0], [r1, g1, b1]])


class SequenceTests(unittest.TestCase):
    def test_undefined_and_defined_length_sequences_are_skipped(self):
        big = False
        # Nested content mixes a child SQ (undefined) inside a fixed item.
        child_item = _element(T_COLS, "US", struct.pack("<H", 7), big, False)
        nested_sq = _sq_undefined(T_SQ_B, [child_item], big, False)
        item = (
            _element(T_ROWS, "US", struct.pack("<H", 3), big, False)
            + nested_sq
        )
        sq1 = _sq_undefined(T_SQ_A, [item, item], big, False)
        sq2 = _sq_defined(T_SQ_B, [_element(T_ROWS, "US", struct.pack("<H", 9), big, False)],
                          big, False)
        pixels = bytes([10, 20, 30, 40])
        desc = gray_desc(2, 2, pixels, wc="128", ww="256")
        elems = [sq1, sq2] + image_elements(desc, big, False)
        data, _, _ = build_dcm(elems, TS_EXPLICIT_LE)
        r = parse(data)
        self.assertEqual(r["sequences"], 2)
        self.assertEqual(r["width"], 2)
        self.assertEqual(r["height"], 2)

    def test_implicit_undefined_sq(self):
        big = False
        item = _element(T_ROWS, "US", struct.pack("<H", 1), big, True)
        sq = _sq_undefined(T_SQ_A, [item], big, True)
        pixels = bytes([0, 255])
        desc = gray_desc(1, 2, pixels)
        elems = [sq] + image_elements(desc, big, True)
        data, _, _ = build_dcm(elems, TS_IMPLICIT_LE)
        r = parse(data)
        self.assertEqual(r["sequences"], 1)
        self.assertEqual(r["first_row"], [[0, 0, 0], [255, 255, 255]])


if __name__ == "__main__":
    unittest.main()
