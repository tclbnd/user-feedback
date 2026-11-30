import pathlib, struct, unittest, zlib
from niftikit.nifti import parse, NiftiError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"

_FMT = {"uint8": "B", "int8": "b", "int16": "h", "uint16": "H",
        "int32": "i", "float32": "f"}
_CODE = {"uint8": 2, "int16": 4, "int32": 8, "float32": 16,
         "rgb24": 128, "int8": 256, "uint16": 512}
_BITPIX = {"uint8": 8, "int8": 8, "int16": 16, "uint16": 16,
           "int32": 32, "float32": 32, "rgb24": 24}


def build(endian="<", dims=(4, 3, 2), datatype="int16", vox_offset=352.0,
          slope=0.0, inter=0.0, values=None, magic=b"n+1\x00",
          sizeof_hdr=348, extender=b"\x00" * 4, bitpix=None,
          payload=None, pad=b""):
    """Assemble a synthetic single-file NIfTI-1 image."""
    ndim = len(dims)
    hdr = bytearray(352)
    struct.pack_into(endian + "i", hdr, 0, sizeof_hdr)
    struct.pack_into(endian + "8h", hdr, 40,
                     *([ndim] + list(dims) + [1] * (7 - ndim)))
    struct.pack_into(endian + "2h", hdr, 70, _CODE[datatype],
                     _BITPIX[datatype] if bitpix is None else bitpix)
    struct.pack_into(endian + "f", hdr, 108, vox_offset)
    struct.pack_into(endian + "2f", hdr, 112, slope, inter)
    hdr[344:348] = magic
    hdr[348:352] = extender
    if payload is None:
        nvox = 1
        for d in dims:
            nvox *= d
        if values is None:
            values = list(range(nvox))
        if datatype == "rgb24":
            payload = bytes(v & 0xFF for v in values)
        else:
            payload = struct.pack(endian + str(nvox) + _FMT[datatype], *values)
    gap = max(0, int(vox_offset) - 352 - len(pad))
    return bytes(hdr) + pad + b"\x00" * gap + payload


class NiftiTests(unittest.TestCase):
    def test_schema_smoke(self):
        r = parse((EX / "brain_i16_le.nii").read_bytes())
        for k in ("endian", "ndim", "shape", "width", "height", "datatype", "picture_crc32"):
            self.assertIn(k, r)

    def test_bad_magic(self):
        with self.assertRaises(NiftiError):
            parse(b"\x00" * 360)

    # -- example files -------------------------------------------------

    def test_example_brain_i16_le(self):
        r = parse((EX / "brain_i16_le.nii").read_bytes())
        self.assertEqual(r["endian"], "le")
        self.assertEqual(r["ndim"], 3)
        self.assertEqual(r["shape"], [6, 4, 3])
        self.assertEqual((r["width"], r["height"], r["slices"]), (6, 4, 3))
        self.assertEqual(r["datatype"], "int16")
        self.assertEqual(r["vox_offset"], 352)
        self.assertTrue(r["scaled"])
        self.assertEqual(r["mid_slice"], 1)
        self.assertEqual(r["pixels"], 24)
        self.assertEqual((r["min_val"], r["max_val"]), (-110.0, 29.0))
        self.assertEqual(len(r["first_row"]), 8)
        self.assertEqual(r["picture_crc32"], "f55be329")

    def test_example_atlas_f32_be(self):
        r = parse((EX / "atlas_f32_be.nii").read_bytes())
        self.assertEqual(r["endian"], "be")
        self.assertEqual(r["shape"], [5, 4, 2])
        self.assertEqual(r["datatype"], "float32")
        self.assertEqual(r["vox_offset"], 416)  # header extension skipped
        self.assertFalse(r["scaled"])           # scl_slope == 0 disables
        self.assertEqual((r["min_val"], r["max_val"]), (-5.0, 4.5))
        self.assertEqual(r["picture_crc32"], "e2d2e40e")

    # -- endianness ----------------------------------------------------

    def test_endian_autodetect_le(self):
        r = parse(build(endian="<", dims=(2, 2, 1), datatype="int16",
                        values=[1, 2, 3, 4]))
        self.assertEqual(r["endian"], "le")

    def test_endian_autodetect_be(self):
        r = parse(build(endian=">", dims=(2, 2, 1), datatype="int16",
                        values=[1, 2, 3, 4]))
        self.assertEqual(r["endian"], "be")
        self.assertEqual(r["min_val"], 1.0)
        self.assertEqual(r["max_val"], 4.0)

    def test_bad_sizeof_hdr(self):
        with self.assertRaises(NiftiError):
            parse(build(sizeof_hdr=999))

    # -- dimensions ----------------------------------------------------

    def test_2d_volume(self):
        r = parse(build(dims=(5, 7), datatype="uint8",
                        values=list(range(35))))
        self.assertEqual(r["ndim"], 2)
        self.assertEqual(r["shape"], [5, 7])
        self.assertEqual(r["slices"], 1)
        self.assertEqual(r["mid_slice"], 0)
        self.assertEqual(r["pixels"], 35)

    def test_4d_uses_t0(self):
        # 2 frames; middle slice must come from frame t=0.
        dims = (2, 2, 3, 2)
        nvox = 2 * 2 * 3 * 2
        values = list(range(nvox))
        r = parse(build(dims=dims, datatype="int32", values=values))
        self.assertEqual(r["ndim"], 4)
        self.assertEqual(r["shape"], [2, 2, 3, 2])
        self.assertEqual(r["mid_slice"], 1)
        # slice 1 of frame 0 holds values 4..7; global range 0..23
        expect = bytes(round(v * 255 / 23) for v in (4, 5, 6, 7))
        self.assertEqual(r["picture_crc32"],
                         format(zlib.crc32(expect) & 0xFFFFFFFF, "08x"))

    def test_bad_ndim(self):
        for bad in (0, 1, 5, 7):
            hdr = bytearray(build(dims=(2, 2)))
            struct.pack_into("<h", hdr, 40, bad)
            with self.assertRaises(NiftiError):
                parse(bytes(hdr))

    def test_nonpositive_dim(self):
        hdr = bytearray(build(dims=(2, 2)))
        struct.pack_into("<h", hdr, 44, 0)  # dim[2] = 0
        with self.assertRaises(NiftiError):
            parse(bytes(hdr))

    # -- datatypes -----------------------------------------------------

    def test_all_datatypes(self):
        vals = {"uint8": [0, 1, 2, 255], "int8": [-5, -1, 0, 7],
                "int16": [-100, 0, 50, 100], "uint16": [0, 10, 20, 30],
                "int32": [-1000, 0, 500, 1000],
                "float32": [-1.5, 0.0, 0.5, 2.5]}
        for dt, v in vals.items():
            r = parse(build(dims=(2, 2, 1), datatype=dt, values=v))
            self.assertEqual(r["datatype"], dt)
            self.assertAlmostEqual(r["min_val"], min(v), places=4)
            self.assertAlmostEqual(r["max_val"], max(v), places=4)

    def test_bitpix_mismatch(self):
        with self.assertRaises(NiftiError):
            parse(build(datatype="int16", bitpix=32))

    def test_unknown_datatype(self):
        hdr = bytearray(build(dims=(2, 2)))
        struct.pack_into("<h", hdr, 70, 64)  # float64 not supported
        with self.assertRaises(NiftiError):
            parse(bytes(hdr))

    # -- scaling -------------------------------------------------------

    def test_slope_inter_applied(self):
        r = parse(build(dims=(2, 2, 1), datatype="int16",
                        values=[0, 10, 20, 30], slope=2.0, inter=5.0))
        self.assertTrue(r["scaled"])
        self.assertEqual(r["min_val"], 5.0)
        self.assertEqual(r["max_val"], 65.0)
        # normalized: 0, 42/43ish ... endpoints exact
        self.assertEqual(r["first_row"][0], 0)

    def test_slope_zero_disables_scaling(self):
        r = parse(build(dims=(2, 2, 1), datatype="int16",
                        values=[1, 2, 3, 4], slope=0.0, inter=99.0))
        self.assertFalse(r["scaled"])
        self.assertEqual((r["min_val"], r["max_val"]), (1.0, 4.0))

    def test_slope_nan_disables_scaling(self):
        r = parse(build(dims=(2, 2, 1), datatype="int16",
                        values=[1, 2, 3, 4], slope=float("nan"), inter=2.0))
        self.assertFalse(r["scaled"])

    # -- normalization -------------------------------------------------

    def test_uint8_unscaled_passthrough(self):
        vals = [0, 5, 250, 255]
        r = parse(build(dims=(2, 2, 1), datatype="uint8", values=vals))
        self.assertEqual(r["first_row"], vals[:4])
        self.assertEqual(r["picture_crc32"],
                         format(zlib.crc32(bytes(vals)) & 0xFFFFFFFF, "08x"))

    def test_uint8_scaled_is_normalized(self):
        r = parse(build(dims=(2, 2, 1), datatype="uint8",
                        values=[0, 1, 2, 3], slope=2.0, inter=0.0))
        self.assertEqual(r["first_row"], [0, 85, 170, 255])

    def test_constant_zero_volume(self):
        r = parse(build(dims=(2, 2, 1), datatype="int16",
                        values=[0, 0, 0, 0]))
        self.assertEqual(r["first_row"], [0, 0, 0, 0])

    def test_constant_nonzero_volume(self):
        r = parse(build(dims=(2, 2, 1), datatype="int16",
                        values=[7, 7, 7, 7]))
        self.assertEqual(r["first_row"], [255, 255, 255, 255])
        self.assertEqual((r["min_val"], r["max_val"]), (7.0, 7.0))

    def test_mid_slice_selection(self):
        # 3 slices of 2x2; slice 1 (middle) holds 40..43, global 0..83
        values = list(range(12))
        values = [v * 7 for v in values]
        r = parse(build(dims=(2, 2, 3), datatype="int16", values=values))
        self.assertEqual(r["mid_slice"], 1)
        expect = bytes(round(v * 255 / 77) for v in (28, 35, 42, 49))
        self.assertEqual(r["picture_crc32"],
                         format(zlib.crc32(expect) & 0xFFFFFFFF, "08x"))

    # -- rgb24 ---------------------------------------------------------

    def test_rgb24(self):
        vals = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120]
        r = parse(build(dims=(2, 2, 1), datatype="rgb24", values=vals))
        self.assertEqual(r["datatype"], "rgb24")
        self.assertEqual(r["first_row"],
                         [[10, 20, 30], [40, 50, 60], [70, 80, 90], [100, 110, 120]])
        self.assertEqual(r["picture_crc32"],
                         format(zlib.crc32(bytes(vals)) & 0xFFFFFFFF, "08x"))
        self.assertEqual((r["min_val"], r["max_val"]), (10.0, 120.0))

    # -- vox_offset / extensions ---------------------------------------

    def test_vox_offset_skips_extension(self):
        data = build(dims=(2, 2, 1), datatype="uint8", values=[9, 8, 7, 6],
                     vox_offset=356.0, extender=b"\x01\x00\x00\x00",
                     pad=b"\xde\xad\xbe\xef")
        r = parse(data)
        self.assertEqual(r["vox_offset"], 356)
        self.assertEqual(r["first_row"], [9, 8, 7, 6])

    def test_vox_offset_too_small(self):
        with self.assertRaises(NiftiError):
            parse(build(dims=(2, 2, 1), datatype="uint8", vox_offset=100.0))

    # -- truncation / malformed input ----------------------------------

    def test_truncated_payload(self):
        data = build(dims=(4, 4, 4), datatype="int32")[:-10]
        with self.assertRaises(NiftiError):
            parse(data)

    def test_too_small_for_header(self):
        with self.assertRaises(NiftiError):
            parse(b"n+1\x00" * 10)

    def test_input_not_bytes(self):
        with self.assertRaises(NiftiError):
            parse("not bytes")

    def test_bytearray_accepted(self):
        r = parse(bytearray(build(dims=(2, 2, 1), datatype="uint8",
                                  values=[1, 2, 3, 4])))
        self.assertEqual(r["pixels"], 4)


if __name__ == "__main__":
    unittest.main()
