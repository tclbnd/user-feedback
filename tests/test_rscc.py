import os
import struct
import unittest
import zlib

from rscckit.rscc import RsccError, decode_frame, parse

EXAMPLES = os.path.join(os.path.dirname(__file__), "..", "examples")


def pack(w, h, bpp, pkts):
    return (b"RSCCSEQ0" + struct.pack("<HHBH", w, h, bpp, len(pkts))
            + b"".join(struct.pack("<I", len(p)) + p for p in pkts))


def length_prefix(n):
    """0..254 in one byte; the 0xFF escape is followed by a little-endian u16."""
    if n <= 254:
        return bytes([n])
    return b"\xff" + struct.pack("<H", n)


def table_bytes(tiles):
    # On-disk entry order is x, w, y, h.
    return b"".join(struct.pack("<HHHH", x, w, y, h) for x, w, y, h in tiles)


def table_segment(tiles, compress=False):
    raw = table_bytes(tiles)
    if not compress:
        return raw  # raw tile tables carry no length prefix
    blob = zlib.compress(raw)
    return length_prefix(len(blob)) + blob


def pixel_segment(pixels, compress=False):
    if not compress:
        return length_prefix(len(pixels)) + pixels
    blob = zlib.compress(pixels)
    return length_prefix(len(blob)) + blob


def frame_packet(tiles, pixels=None, compress_table=False,
                 compress_pixels=False):
    head = struct.pack("<H", len(tiles))
    if not tiles:
        return head  # heartbeat: just the count
    if pixels is None:
        pixels = bytes(sum(w * h for _, w, _, h in tiles))
    return (head
            + table_segment(tiles, compress_table)
            + pixel_segment(pixels, compress_pixels))


def decode(pkt, width, height, bpp=8, canvas=None):
    """Run one packet through decode_frame with a fresh/shared canvas."""
    comp = bpp // 8
    if canvas is None:
        canvas = bytearray(width * height * comp)
    info = decode_frame(pkt, width, height, comp, canvas)
    return info, canvas


def grid(canvas, width, height):
    return [list(canvas[r * width:(r + 1) * width]) for r in range(height)]


class HeaderTests(unittest.TestCase):
    def test_bad_magic(self):
        with self.assertRaises(RsccError):
            parse(b"NOTRSCC!" + bytes(20))

    def test_truncated_header(self):
        with self.assertRaises(RsccError):
            parse(b"RSCCSEQ0" + bytes(6))

    def test_invalid_bpp(self):
        with self.assertRaises(RsccError):
            parse(b"RSCCSEQ0" + struct.pack("<HHBH", 4, 4, 12, 0))

    def test_frame_table_truncated(self):
        data = b"RSCCSEQ0" + struct.pack("<HHBH", 4, 4, 8, 1) + b"\x05"
        with self.assertRaises(RsccError):
            parse(data)

    def test_frame_payload_truncated(self):
        # Declares a 40-byte packet but provides none.
        data = b"RSCCSEQ0" + struct.pack("<HHBH", 4, 4, 8, 1) + struct.pack("<I", 40)
        with self.assertRaises(RsccError):
            parse(data)

    def test_oversized_canvas_rejected_without_allocation(self):
        data = b"RSCCSEQ0" + struct.pack("<HHBH", 65535, 65535, 32, 0)
        with self.assertRaises(RsccError):
            parse(data)


class RawTileTests(unittest.TestCase):
    def test_single_raw_square_tile(self):
        # 2x2 8bpp full tile of identical bytes -> same CRC either orientation
        pkt = frame_packet([(0, 2, 0, 2)], bytes([0x33] * 4))
        out = parse(pack(2, 2, 8, [pkt]))
        f0 = out["frames"][0]
        self.assertTrue(f0["ok"] and f0["emitted"] and f0["keyframe"])
        self.assertEqual(f0["crc32"], "%08x" % zlib.crc32(bytes([0x33] * 4)))

    def test_entry_field_order_is_x_w_y_h(self):
        # 3-wide, 2-high tile at x=1, y=1 on a 5x4 canvas.  Distinct stored
        # rows verify both placement and the bottom-up row flip.
        rows = [bytes([10, 11, 12]), bytes([20, 21, 22])]
        pkt = frame_packet([(1, 3, 1, 2)], rows[0] + rows[1])
        _, canvas = decode(pkt, 5, 4)
        self.assertEqual(grid(canvas, 5, 4), [
            [0, 0, 0, 0, 0],
            [0, 20, 21, 22, 0],  # stored row 1 -> canvas row y
            [0, 10, 11, 12, 0],  # stored row 0 -> canvas row y + h - 1
            [0, 0, 0, 0, 0],
        ])

    def test_full_frame_bottom_up_orientation(self):
        w, h = 4, 3
        stored = b"".join(bytes([r + 1] * w) for r in range(h))  # rows 1,2,3
        pkt = frame_packet([(0, w, 0, h)], stored)
        _, canvas = decode(pkt, w, h)
        self.assertEqual(grid(canvas, w, h), [
            [3, 3, 3, 3],
            [2, 2, 2, 2],
            [1, 1, 1, 1],
        ])

    def test_twentyfour_bpp_stride(self):
        w, h, bpp = 2, 2, 24
        px = bytes(range(1, 13))  # 4 pixels * 3 bytes
        pkt = frame_packet([(0, w, 0, h)], px)
        info, canvas = decode(pkt, w, h, bpp)
        self.assertTrue(info["ok"] and info["keyframe"])
        self.assertEqual(bytes(canvas), px[w * 3:] + px[:w * 3])  # flipped rows

    def test_sixteen_bpp(self):
        w, h, bpp = 2, 2, 16
        px = bytes([1, 2, 3, 4, 5, 6, 7, 8])
        pkt = frame_packet([(0, w, 0, h)], px)
        info, canvas = decode(pkt, w, h, bpp)
        self.assertTrue(info["ok"])
        self.assertEqual(bytes(canvas), px[4:] + px[:4])


class CompressedTests(unittest.TestCase):
    def test_compressed_pixel_payload(self):
        w, h = 8, 4
        pixels = bytes((r * w + c) & 0xFF for r in range(h) for c in range(w))
        pkt = frame_packet([(0, w, 0, h)], pixels, compress_pixels=True)
        self.assertIn(b"\x78\x9c", pkt)  # genuinely deflated
        info, canvas = decode(pkt, w, h)
        self.assertTrue(info["ok"] and info["keyframe"])
        self.assertEqual(canvas[:w], pixels[(h - 1) * w:])  # top gets last row
        self.assertEqual(canvas[-w:], pixels[:w])           # bottom first row

    def test_compressed_tile_table(self):
        tiles = [(2 * i, 2, 0, 2) for i in range(6)]
        pkt = frame_packet(tiles, bytes(range(24)), compress_table=True)
        info, canvas = decode(pkt, 16, 8)
        self.assertTrue(info["ok"] and info["emitted"])
        self.assertEqual(info["tiles"], 6)
        self.assertFalse(info["keyframe"])

    def test_both_segments_compressed_roundtrip(self):
        tiles = [(0, 4, 0, 2), (4, 4, 2, 2)]
        pkt = frame_packet(tiles, bytes(range(1, 17)),
                           compress_table=True, compress_pixels=True)
        info, _ = decode(pkt, 8, 4)
        self.assertTrue(info["ok"])
        self.assertEqual(info["tiles"], 2)

    def test_compressed_and_raw_produce_identical_canvas(self):
        w, h = 6, 4
        pixels = bytes((i * 7) & 0xFF for i in range(w * h))
        raw = frame_packet([(0, w, 0, h)], pixels)
        zipped = frame_packet([(0, w, 0, h)], pixels, compress_pixels=True)
        _, a = decode(raw, w, h)
        _, b = decode(zipped, w, h)
        self.assertEqual(bytes(a), bytes(b))


class ManyTilesTests(unittest.TestCase):
    def test_more_than_five_tiles(self):
        tiles = [(i, 1, 0, 1) for i in range(8)]
        pkt = frame_packet(tiles, bytes(range(8)))
        info, _ = decode(pkt, 8, 2)
        self.assertTrue(info["ok"])
        self.assertEqual(info["tiles"], 8)

    def test_dense_small_tiles_over_thirty_two(self):
        # 36 one-byte tiles in a 6x6 grid.
        tiles = [(c, 1, r, 1) for r in range(6) for c in range(6)]
        pkt = frame_packet(tiles, bytes(range(36)))
        info, canvas = decode(pkt, 6, 6)
        self.assertTrue(info["ok"])
        self.assertEqual(info["tiles"], 36)
        self.assertEqual(list(canvas), list(range(36)))

    def test_dense_tiles_with_compressed_table(self):
        tiles = [(c, 1, r, 1) for r in range(6) for c in range(6)]
        pkt = frame_packet(tiles, bytes(range(36)), compress_table=True)
        info, canvas = decode(pkt, 6, 6)
        self.assertTrue(info["ok"])
        self.assertEqual(info["tiles"], 36)
        self.assertEqual(list(canvas), list(range(36)))

    def test_raw_table_whose_first_entry_mimics_zlib_header(self):
        # x = 0x9c78 makes the raw table start with bytes 78 9c, exactly like a
        # zlib CMF/FLG header.  It must still be parsed as a raw (prefix-less)
        # table rather than misdetected as a compressed one.
        ent = struct.pack("<HHHH", 0x9C78, 1, 0, 1)
        pkt = struct.pack("<H", 1) + ent + bytes([1, 77])
        info, canvas = decode(pkt, 41000, 2)
        self.assertTrue(info["ok"])
        self.assertEqual(canvas[0x9C78], 77)


class LargeSegmentTests(unittest.TestCase):
    def test_raw_pixel_segment_over_255_bytes(self):
        w, h = 18, 16  # 288 raw bytes -> escaped length prefix
        pixels = bytes(i & 0xFF for i in range(w * h))
        seg = pixel_segment(pixels)
        self.assertEqual(seg[:1], b"\xff")
        pkt = frame_packet([(0, w, 0, h)], pixels)
        info, canvas = decode(pkt, w, h)
        self.assertTrue(info["ok"] and info["keyframe"])
        expected = bytearray(w * h)
        for r in range(h):  # mirror the decoder's bottom-up blit
            expected[r * w:(r + 1) * w] = pixels[(h - 1 - r) * w:(h - r) * w]
        self.assertEqual(bytes(canvas), bytes(expected))

    def test_compressed_pixel_segment_declared_over_255(self):
        w, h = 20, 16  # 320 raw bytes of compressible data
        pixels = bytes(range(20)) * h
        blob = zlib.compress(pixels)
        pkt = (struct.pack("<H", 1) + table_bytes([(0, w, 0, h)])
               + length_prefix(len(blob)) + blob)
        info, _ = decode(pkt, w, h)
        self.assertTrue(info["ok"] and info["keyframe"])

    def test_length_prefix_escape_forms(self):
        self.assertEqual(length_prefix(0), b"\x00")
        self.assertEqual(length_prefix(254), b"\xfe")
        self.assertEqual(length_prefix(255), b"\xff" + struct.pack("<H", 255))
        self.assertEqual(length_prefix(300), b"\xff" + struct.pack("<H", 300))
        self.assertEqual(length_prefix(65535), b"\xff" + struct.pack("<H", 65535))

    def test_escaped_pixel_prefix_roundtrips_256_bytes(self):
        # Build a 256-byte *raw* payload: the prefix must use the escape form.
        w, h = 16, 16
        pixels = bytes((i * 3) & 0xFF for i in range(256))
        pkt = frame_packet([(0, w, 0, h)], pixels)
        self.assertEqual(pkt[10:11], b"\xff")  # prefix sits after 8-byte table
        info, canvas = decode(pkt, w, h)
        self.assertTrue(info["ok"])
        self.assertEqual(len(canvas), 256)


class HeartbeatTests(unittest.TestCase):
    def test_zero_tile_heartbeat(self):
        info, canvas = decode(struct.pack("<H", 0), 4, 4)
        self.assertTrue(info["ok"])
        self.assertFalse(info["emitted"] or info["keyframe"])
        self.assertEqual(info["tiles"], 0)
        self.assertIsNone(info["crc32"])
        self.assertEqual(bytes(canvas), bytes(16))

    def test_heartbeat_between_updates_keeps_canvas(self):
        w, h = 4, 2
        canvas = bytearray(w * h)
        key = frame_packet([(0, w, 0, h)], bytes([7] * (w * h)))
        beat = struct.pack("<H", 0)
        kf = decode_frame(key, w, h, 1, canvas)
        hb = decode_frame(beat, w, h, 1, canvas)
        self.assertTrue(kf["keyframe"])
        self.assertTrue(hb["ok"] and not hb["emitted"])
        self.assertIsNone(hb["crc32"])
        self.assertEqual(bytes(canvas), bytes([7] * (w * h)))


class KeyframeTests(unittest.TestCase):
    def test_partial_tile_is_not_keyframe(self):
        info, _ = decode(frame_packet([(1, 2, 1, 2)], bytes(4)), 4, 4)
        self.assertFalse(info["keyframe"])

    def test_two_tiles_jointly_cover_canvas(self):
        tiles = [(0, 2, 0, 2), (2, 2, 0, 2)]
        info, _ = decode(frame_packet(tiles, bytes(range(8))), 4, 2)
        self.assertTrue(info["keyframe"])

    def test_covering_need_not_be_one_rectangle(self):
        tiles = [(0, 4, 0, 1), (0, 4, 1, 2), (0, 4, 3, 1)]
        info, _ = decode(frame_packet(tiles, bytes(range(16))), 4, 4)
        self.assertTrue(info["keyframe"])

    def test_almost_covering_is_not_keyframe(self):
        # Leaves the final column untouched.
        tiles = [(0, 3, 0, 4)]
        info, _ = decode(frame_packet(tiles, bytes(12)), 4, 4)
        self.assertFalse(info["keyframe"])


class ReferenceCanvasTests(unittest.TestCase):
    def test_second_frame_updates_persistent_canvas(self):
        w, h = 4, 2
        canvas = bytearray(w * h)
        decode_frame(frame_packet([(0, w, 0, h)], bytes([0] * 8)), w, h, 1, canvas)
        upd = frame_packet([(1, 2, 0, 1)], bytes([9, 9]))
        info = decode_frame(upd, w, h, 1, canvas)
        self.assertFalse(info["keyframe"])
        self.assertEqual(grid(canvas, w, h), [[0, 9, 9, 0], [0, 0, 0, 0]])

    def test_later_tile_overwrites_earlier_pixels(self):
        w, h = 2, 2
        canvas = bytearray(4)
        decode_frame(frame_packet([(0, 2, 0, 2)], bytes([1, 2, 3, 4])), w, h, 1, canvas)
        decode_frame(frame_packet([(0, 1, 1, 1)], bytes([9])), w, h, 1, canvas)
        # 1x1 tile at bottom-left; stored row flips onto canvas row y+h-1 = 1
        self.assertEqual(grid(canvas, w, h), [[3, 4], [9, 2]])


class BadFrameTests(unittest.TestCase):
    def assert_failed(self, frame):
        self.assertFalse(frame["ok"])
        self.assertFalse(frame["emitted"] or frame["keyframe"])
        self.assertEqual(frame["tiles"], 0)
        self.assertIsNone(frame["crc32"])

    def test_out_of_bounds_tile_is_isolated(self):
        good = frame_packet([(0, 2, 0, 2)], bytes([1] * 4))
        bad = frame_packet([(6, 4, 0, 2)], bytes([2] * 8))
        out = parse(pack(8, 8, 8, [good, bad, good]))
        self.assertTrue(out["frames"][0]["ok"])
        self.assert_failed(out["frames"][1])
        self.assertTrue(out["frames"][2]["ok"])
        self.assertEqual(out["frames"][0]["crc32"], out["frames"][2]["crc32"])

    def test_zero_sized_tile_is_isolated(self):
        out = parse(pack(8, 8, 8, [frame_packet([(0, 0, 0, 2)], b"")]))
        self.assert_failed(out["frames"][0])

    def test_truncated_pixel_segment_is_isolated(self):
        tiles = [(0, 2, 0, 2)]
        pkt = struct.pack("<H", 1) + table_bytes(tiles) + bytes([4, 9, 9])
        self.assert_failed(parse(pack(8, 8, 8, [pkt]))["frames"][0])

    def test_corrupt_zlib_is_isolated(self):
        tiles = [(0, 2, 0, 2)]
        pkt = (struct.pack("<H", 1) + table_bytes(tiles)
               + length_prefix(4) + b"\x78\x9c\x00\x00")
        self.assert_failed(parse(pack(8, 8, 8, [pkt]))["frames"][0])

    def test_trailing_bytes_is_isolated(self):
        pkt = frame_packet([(0, 2, 0, 2)], bytes([1] * 4)) + b"\x00"
        self.assert_failed(parse(pack(8, 8, 8, [pkt]))["frames"][0])

    def test_heartbeat_with_trailing_bytes_is_isolated(self):
        pkt = struct.pack("<H", 0) + b"\x01"
        self.assert_failed(parse(pack(8, 8, 8, [pkt]))["frames"][0])

    def test_bad_frame_does_not_poison_later_canvas(self):
        good = frame_packet([(0, 2, 0, 2)], bytes([5] * 4))
        bad = frame_packet([(9, 2, 0, 2)], bytes([6] * 4))
        out = parse(pack(8, 8, 8, [good, bad, good]))
        self.assert_failed(out["frames"][1])
        self.assertEqual(out["frames"][2]["crc32"], out["frames"][0]["crc32"])

    def test_too_small_packet_is_isolated(self):
        out = parse(pack(4, 4, 8, [b"\x01"]))
        self.assert_failed(out["frames"][0])


class ExampleFileTests(unittest.TestCase):
    @staticmethod
    def _load(name):
        with open(os.path.join(EXAMPLES, name), "rb") as fh:
            return parse(fh.read())

    def test_desktop_raw(self):
        out = self._load("desktop_raw.rscc")
        self.assertEqual((out["width"], out["height"], out["bpp"]), (6, 4, 8))
        f0, f1 = out["frames"]
        self.assertTrue(f0["ok"] and f0["keyframe"] and f0["tiles"] == 1)
        self.assertTrue(f1["ok"] and not f1["keyframe"] and f1["tiles"] == 1)
        self.assertIsNotNone(f0["crc32"] and f1["crc32"])

    def test_desktop_tiles(self):
        out = self._load("desktop_tiles.rscc")
        self.assertEqual((out["width"], out["height"], out["bpp"]), (16, 8, 8))
        f0, f1 = out["frames"]
        self.assertTrue(f0["ok"] and f0["keyframe"] and f0["tiles"] == 1)
        # Compressed tile table + six pixel tiles in the second frame.
        self.assertTrue(f1["ok"] and not f1["keyframe"] and f1["tiles"] == 6)
        self.assertIsNotNone(f1["crc32"])


if __name__ == "__main__":
    unittest.main()
