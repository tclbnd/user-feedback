import pathlib, struct, unittest
from viffkit.viff import parse, ViffError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


def build_viff(*, width, height, bands=1, storage=1, endian=">", planes,
               maps=(), map_scheme=0, map_storage=1, encode=0, machdep=None):
    """Build a synthetic VIFF file with the native 1024-byte header."""
    if machdep is None:
        machdep = 2 if endian == ">" else 8
    hdr = bytearray(1024)
    hdr[0] = 0xAB
    hdr[1] = 1  # file_type
    hdr[2] = 1  # release
    hdr[3] = 3  # version
    hdr[4] = machdep
    hdr[8:8 + 11] = b"Khoros VIFF"

    def put(off, val):
        hdr[off:off + 4] = struct.pack(endian + "I", val)

    num_maps = len(maps)
    if map_scheme == 1 and bands:  # ONEPERBAND: tables per band
        num_maps = len(maps) // bands
    put(520, width)            # row_size
    put(524, height)           # col_size
    put(560, bands)            # num_data_bands
    put(564, storage)          # data_storage_type
    put(568, encode)           # data_encode_scheme
    put(572, map_scheme)       # map_scheme
    put(576, map_storage if maps else 0)  # map_storage_type
    put(580, num_maps)         # num_of_maps
    put(584, len(maps[0]) if maps else 0)  # map_row_size
    put(592, 1 if maps else 0)  # map_enable

    body = bytearray()
    for m in maps:
        body += bytes(m)
    for p in planes:
        if storage == 0:  # 1-bit, planes are pre-packed bytes
            body += bytes(p)
        elif storage == 1:
            body += bytes(p)
        elif storage == 2:
            body += struct.pack(endian + "H" * len(p), *p)
        elif storage == 4:
            body += struct.pack(endian + "I" * len(p), *p)
        elif storage == 5:
            body += struct.pack(endian + "f" * len(p), *p)
    return bytes(hdr + body)


class ViffTests(unittest.TestCase):
    def test_examples(self):
        r = parse((EX / "rgb_be.xv").read_bytes())
        self.assertEqual(r["width"], 10)
        self.assertEqual(r["height"], 6)
        self.assertEqual(r["endian"], "BE")

    def test_rgb_be_example_full(self):
        r = parse((EX / "rgb_be.xv").read_bytes())
        self.assertEqual(r["bands"], 3)
        self.assertEqual(r["storage_type"], 1)
        self.assertEqual(r["has_colormap"], False)
        self.assertEqual(r["pixels"], 60)
        self.assertEqual(r["first_row"][0], [0, 40, 250, 255])
        self.assertEqual(r["first_row"][7], [119, 201, 173, 255])
        self.assertEqual(len(r["first_row"]), 8)
        self.assertEqual(r["picture_crc32"], "b4f6c900")

    def test_pal_le_example_full(self):
        r = parse((EX / "pal_le.xv").read_bytes())
        self.assertEqual((r["width"], r["height"]), (12, 8))
        self.assertEqual(r["endian"], "LE")
        self.assertEqual(r["bands"], 1)
        self.assertEqual(r["storage_type"], 1)
        self.assertEqual(r["has_colormap"], True)
        self.assertEqual(r["pixels"], 96)
        self.assertEqual(r["first_row"][0], [0, 240, 20, 255])
        self.assertEqual(r["first_row"][5], [240, 30, 63, 255])
        self.assertEqual(r["picture_crc32"], "0ef15ef9")

    def test_bad_magic(self):
        with self.assertRaises(ViffError):
            parse(b"\x00" * 1024)

    def test_truncated_header(self):
        with self.assertRaises(ViffError):
            parse(b"\xab" * 100)
        with self.assertRaises(ViffError):
            parse(b"")

    def test_unknown_machine_dependency(self):
        data = bytearray(build_viff(width=1, height=1, planes=[[7]]))
        data[4] = 99
        with self.assertRaises(ViffError):
            parse(bytes(data))

    def test_bad_dimensions(self):
        data = bytearray(build_viff(width=1, height=1, planes=[[7]]))
        data[520:524] = struct.pack(">I", 0)
        with self.assertRaises(ViffError):
            parse(bytes(data))

    def test_bad_band_count(self):
        for bands in (0, 5):
            data = bytearray(build_viff(width=1, height=1, planes=[[7]]))
            data[560:564] = struct.pack(">I", bands)
            with self.assertRaises(ViffError):
                parse(bytes(data))

    def test_unsupported_storage_type(self):
        data = bytearray(build_viff(width=1, height=1, planes=[[7]]))
        data[564:568] = struct.pack(">I", 7)  # double: not supported
        with self.assertRaises(ViffError):
            parse(bytes(data))

    def test_unsupported_encode_scheme(self):
        data = bytearray(build_viff(width=1, height=1, planes=[[7]]))
        data[568:572] = struct.pack(">I", 1)
        with self.assertRaises(ViffError):
            parse(bytes(data))

    def test_truncated_pixels(self):
        data = build_viff(width=4, height=4, planes=[[0] * 16])
        with self.assertRaises(ViffError):
            parse(data[:-1])

    def test_truncated_colormap(self):
        data = build_viff(width=2, height=1, planes=[[0, 1]],
                          maps=[[0, 128], [0, 128], [0, 128]], map_scheme=2)
        with self.assertRaises(ViffError):
            parse(data[:1024 + 4])  # cut inside the map data

    def test_bit_image(self):
        # 10x2, row 0: 10110000 01 -> bits MSB first
        planes = [[0b10110000, 0b01000000, 0b00000000, 0b00000000]]
        r = parse(build_viff(width=10, height=2, storage=0, planes=planes))
        self.assertEqual(r["storage_type"], 0)
        row0 = [px[0] for px in [r["first_row"][i] for i in range(8)]]
        self.assertEqual(row0, [255, 0, 255, 255, 0, 0, 0, 0])

    def test_short_be_normalization(self):
        r = parse(build_viff(width=4, height=1, storage=2, endian=">",
                             planes=[[100, 200, 300, 400]]))
        self.assertEqual(r["endian"], "BE")
        self.assertEqual([px[0] for px in r["first_row"]], [0, 85, 170, 255])

    def test_short_le_normalization(self):
        r = parse(build_viff(width=4, height=1, storage=2, endian="<",
                             planes=[[100, 200, 300, 400]]))
        self.assertEqual(r["endian"], "LE")
        self.assertEqual([px[0] for px in r["first_row"]], [0, 85, 170, 255])

    def test_int_normalization(self):
        r = parse(build_viff(width=3, height=1, storage=4,
                             planes=[[1000, 2000, 3000]]))
        self.assertEqual([px[0] for px in r["first_row"]], [0, 128, 255])

    def test_float_normalization(self):
        r = parse(build_viff(width=3, height=1, storage=5,
                             planes=[[1.0, 2.0, 3.0]]))
        self.assertEqual([px[0] for px in r["first_row"]], [0, 128, 255])

    def test_float_constant_plane(self):
        r = parse(build_viff(width=2, height=2, storage=5,
                             planes=[[4.5, 4.5, 4.5, 4.5]]))
        self.assertEqual(r["first_row"][0], [0, 0, 0, 255])

    def test_global_normalization_across_bands(self):
        # min/max are computed over all bands, not per band
        r = parse(build_viff(width=2, height=1, bands=2, storage=2,
                             planes=[[0, 128], [255, 128]]))
        # 2-band is grayscale + alpha: gray from band 0, alpha from band 1
        self.assertEqual(r["first_row"][0], [0, 0, 0, 255])
        self.assertEqual(r["first_row"][1], [128, 128, 128, 128])

    def test_two_band_gray_alpha(self):
        r = parse(build_viff(width=2, height=1, bands=2,
                             planes=[[10, 20], [200, 100]]))
        self.assertEqual(r["first_row"], [[10, 10, 10, 200], [20, 20, 20, 100]])

    def test_four_band_rgba(self):
        r = parse(build_viff(width=1, height=1, bands=4,
                             planes=[[1], [2], [3], [4]]))
        self.assertEqual(r["first_row"], [[1, 2, 3, 4]])

    def test_shared_colormap(self):
        maps = [[0, 255], [255, 0], [16, 32]]  # R, G, B tables, 2 entries
        r = parse(build_viff(width=2, height=1, planes=[[0, 1]],
                             maps=maps, map_scheme=2))
        self.assertEqual(r["has_colormap"], True)
        self.assertEqual(r["first_row"],
                         [[0, 255, 16, 255], [255, 0, 32, 255]])

    def test_oneperband_colormap_single_map(self):
        # 3 bands, one lookup table per band
        maps = [[0, 10], [0, 20], [0, 30]]
        r = parse(build_viff(width=2, height=1, bands=3,
                             planes=[[0, 1], [1, 0], [1, 1]],
                             maps=maps, map_scheme=1))
        self.assertEqual(r["first_row"], [[0, 20, 30, 255], [10, 0, 30, 255]])

    def test_oneperband_palette(self):
        # 1 band, 3 tables (R, G, B) marked one-per-band
        maps = [[5, 6], [7, 8], [9, 10]]
        r = parse(build_viff(width=2, height=1, planes=[[1, 0]],
                             maps=maps, map_scheme=1))
        self.assertEqual(r["first_row"], [[6, 8, 10, 255], [5, 7, 9, 255]])

    def test_colormap_index_out_of_range(self):
        maps = [[0, 255], [0, 255], [0, 255]]  # only 2 entries
        data = build_viff(width=1, height=1, planes=[[5]],
                          maps=maps, map_scheme=2)
        with self.assertRaises(ViffError):
            parse(data)

    def test_bad_map_storage_type(self):
        data = bytearray(build_viff(width=1, height=1, planes=[[0]],
                                    maps=[[0], [0], [0]], map_scheme=2,
                                    map_storage=2))
        with self.assertRaises(ViffError):
            parse(bytes(data))

    def test_first_row_capped_at_eight(self):
        r = parse(build_viff(width=16, height=1, planes=[list(range(16))]))
        self.assertEqual(len(r["first_row"]), 8)
        self.assertEqual(r["first_row"][0], [0, 0, 0, 255])
        self.assertEqual(r["first_row"][7], [7, 7, 7, 255])


if __name__ == "__main__":
    unittest.main()
