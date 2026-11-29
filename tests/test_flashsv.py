import pathlib
import struct
import unittest
import zlib

from flashsvkit.flashsv import FlashsvError, parse

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


# ---------------------------------------------------------------------------
# Reference encoder helpers (independent of the decoder under test).
# ---------------------------------------------------------------------------

def frame_header(block_w, block_h, image_w, image_h):
    """Build a 4-byte big-endian Screen Video v1 frame header."""
    b0 = ((block_w // 16) - 1) << 4 | ((block_h // 16) - 1)
    b1 = image_w >> 4
    b2 = ((image_w & 0x0F) << 4) | (image_h >> 8)
    b3 = image_h & 0xFF
    return bytes((b0, b1, b2, b3))


def block_entry(payload):
    """Prefix a (possibly empty) zlib payload with its u16 big-endian length."""
    return struct.pack(">H", len(payload)) + payload


def zlib_tile(pixels):
    return zlib.compress(bytes(pixels))


def tile_pixels(canvas, width, x, y, w, h):
    out = bytearray()
    for r in range(h):
        start = ((y + r) * width + x) * 3
        out += canvas[start:start + w * 3]
    return out


def make_packet(canvas, width, height, block_w, block_h, *, tight_edges=False):
    """Encode every canvas tile into one complete keyframe packet."""
    cols = (width + block_w - 1) // block_w
    rows = (height + block_h - 1) // block_h
    body = bytearray(frame_header(block_w, block_h, width, height))
    for idx in range(cols * rows):
        x = (idx % cols) * block_w
        y = (idx // cols) * block_h
        vis_w = min(block_w, width - x)
        vis_h = min(block_h, height - y)
        if tight_edges and (vis_w < block_w or vis_h < block_h):
            payload = zlib_tile(tile_pixels(canvas, width, x, y, vis_w, vis_h))
        else:
            full = bytearray(block_w * block_h * 3)
            for r in range(vis_h):
                src = ((y + r) * width + x) * 3
                dst = r * block_w * 3
                full[dst:dst + vis_w * 3] = canvas[src:src + vis_w * 3]
            payload = zlib_tile(full)
        body += block_entry(payload)
    return bytes(body)


def make_packet_prefix(canvas, width, height, block_w, block_h, count, *,
                       skips=(), tight_edges=False):
    """Encode only the leading ``count`` tiles; indices in skips are 0-len."""
    cols = (width + block_w - 1) // block_w
    body = bytearray(frame_header(block_w, block_h, width, height))
    for idx in range(count):
        x = (idx % cols) * block_w
        y = (idx // cols) * block_h
        vis_w = min(block_w, width - x)
        vis_h = min(block_h, height - y)
        if idx in skips:
            body += block_entry(b"")
            continue
        if tight_edges and (vis_w < block_w or vis_h < block_h):
            payload = zlib_tile(tile_pixels(canvas, width, x, y, vis_w, vis_h))
        else:
            full = bytearray(block_w * block_h * 3)
            for r in range(vis_h):
                src = ((y + r) * width + x) * 3
                dst = r * block_w * 3
                full[dst:dst + vis_w * 3] = canvas[src:src + vis_w * 3]
            payload = zlib_tile(full)
        body += block_entry(payload)
    return bytes(body)


def make_packet_with_skips(entries):
    """Build a packet from an explicit list of payloads (b"" marks a skip)."""
    body = bytearray(entries["header"])
    for payload in entries["tiles"]:
        body += block_entry(payload)
    return bytes(body)


def container(packets, reserved=0):
    head = struct.pack("<4sHH", b"FSV1", reserved, len(packets))
    out = bytearray(head)
    for pkt in packets:
        out += struct.pack("<I", len(pkt)) + pkt
    return bytes(out)


def solid_canvas(width, height, bgr):
    return bytearray(bytes(bgr) * (width * height))


def canvas_crc(canvas):
    return "%08x" % (zlib.crc32(bytes(canvas)) & 0xFFFFFFFF)


class FlashsvTests(unittest.TestCase):
    def test_schema_smoke(self):
        r = parse((EX / "partial_tiles.fsv1").read_bytes())
        for k in ("width", "height", "frames", "frame_crcs", "crc32"):
            self.assertIn(k, r)

    def test_bad_magic(self):
        with self.assertRaises(FlashsvError):
            parse(b"NOPE" + b"\x00" * 16)

    # ------------------------------------------------------------------
    # Bundled sample streams.
    # ------------------------------------------------------------------

    def test_partial_tiles_sample(self):
        r = parse((EX / "partial_tiles.fsv1").read_bytes())
        self.assertEqual(r["width"], 400)
        self.assertEqual(r["height"], 21)
        self.assertEqual(r["frames"], 1)
        self.assertEqual(r["block_sizes"], [[16, 16]])
        self.assertEqual(r["updated_blocks"], 4)
        self.assertEqual(r["skipped_blocks"], 0)
        self.assertEqual(len(r["first_pixel_bgr"]), 3)
        self.assertEqual(r["frame_crcs"], ["28444429"])
        self.assertEqual(r["crc32"], "28444429")

    def test_delta_clip_sample(self):
        r = parse((EX / "delta_clip.fsv1").read_bytes())
        self.assertEqual((r["width"], r["height"]), (512, 32))
        self.assertEqual(r["frames"], 3)
        self.assertEqual(r["block_sizes"], [[16, 16], [16, 16], [32, 16]])
        self.assertEqual(r["updated_blocks"], 6)
        self.assertEqual(r["skipped_blocks"], 4)
        self.assertEqual(r["frame_crcs"],
                         ["a255f15b", "888fe4e9", "2e827e57"])
        self.assertEqual(r["crc32"], "43ef381e")
        self.assertEqual(len(r["first_pixel_bgr"]), 3)

    # ------------------------------------------------------------------
    # Round trips with the reference encoder.
    # ------------------------------------------------------------------

    def test_full_keyframe_full_edge_blocks(self):
        w, h, bw, bh = 40, 25, 16, 16
        canvas = bytearray((i % 256 for i in range(w * h * 3)))
        pkt = make_packet(canvas, w, h, bw, bh)
        r = parse(container([pkt]))
        self.assertEqual((r["width"], r["height"]), (w, h))
        self.assertEqual(r["frames"], 1)
        cols = (w + bw - 1) // bw
        rows = (h + bh - 1) // bh
        self.assertEqual(r["updated_blocks"], cols * rows)
        self.assertEqual(r["skipped_blocks"], 0)
        self.assertEqual(r["frame_crcs"], [canvas_crc(canvas)])
        self.assertEqual(r["crc32"], canvas_crc(canvas))
        self.assertEqual(r["first_pixel_bgr"], list(canvas[:3]))

    def test_full_keyframe_tight_edge_blocks(self):
        w, h, bw, bh = 40, 25, 16, 16
        canvas = bytearray((i % 256 for i in range(w * h * 3)))
        pkt = make_packet(canvas, w, h, bw, bh, tight_edges=True)
        r = parse(container([pkt]))
        self.assertEqual(r["frame_crcs"], [canvas_crc(canvas)])
        self.assertEqual(r["crc32"], canvas_crc(canvas))

    def test_delta_skip_keeps_previous_pixels(self):
        w, h, bw, bh = 32, 16, 16, 16
        c0 = solid_canvas(w, h, (10, 20, 30))
        c1 = bytearray(c0)
        # repaint only the second tile (index 1) red.
        for r in range(bh):
            start = (r * w + bw) * 3
            c1[start:start + bw * 3] = bytes((0, 0, 255)) * bw

        p0 = make_packet(c0, w, h, bw, bh)
        # Tiles 0 (explicit 0-byte skip) and 1 (repainted) form the packet
        # prefix; a 32x16 frame with 16x16 blocks holds a 2x1 grid.
        p1 = make_packet_prefix(c1, w, h, bw, bh, count=2, skips=(0,))
        r = parse(container([p0, p1]))
        self.assertEqual(r["frames"], 2)
        self.assertEqual(r["updated_blocks"], 2 + 1)
        self.assertEqual(r["skipped_blocks"], 1)
        self.assertEqual(r["frame_crcs"][1], canvas_crc(c1))

    def test_explicit_zero_length_skip_blocks(self):
        w, h, bw, bh = 32, 16, 16, 16
        c0 = solid_canvas(w, h, (1, 2, 3))
        p0 = make_packet(c0, w, h, bw, bh)
        hdr = frame_header(bw, bh, w, h)
        new_tile = zlib_tile(bytes((9, 8, 7)) * (bw * bh))
        # tile 0 unchanged (skip), tile 1 repainted.
        p1 = make_packet_with_skips({
            "header": hdr,
            "tiles": [b"", new_tile],
        })
        r = parse(container([p0, p1]))
        self.assertEqual(r["frames"], 2)
        self.assertEqual(r["skipped_blocks"], 1)
        self.assertEqual(r["updated_blocks"], 2 + 1)
        expected = bytearray(c0)
        for row in range(bh):
            dst = (row * w + bw) * 3
            expected[dst:dst + bw * 3] = bytes((9, 8, 7)) * bw
        self.assertEqual(r["frame_crcs"][1], canvas_crc(expected))

    def test_block_size_change_between_frames(self):
        w, h = 64, 32
        c0 = solid_canvas(w, h, (4, 5, 6))
        c1 = bytearray(c0)
        for r in range(16):
            start = (r * w + 32) * 3
            c1[start:start + 32 * 3] = bytes((7, 8, 9)) * 32
        p0 = make_packet(c0, w, h, 16, 16)
        # New 32x16 grid: tile 0 explicitly skipped, tile 1 is the second
        # top-row rectangle at x=32, y=0 spanning 32x16.
        p1 = make_packet_prefix(c1, w, h, 32, 16, count=2, skips=(0,))
        r = parse(container([p0, p1]))
        self.assertEqual(r["block_sizes"], [[16, 16], [32, 16]])
        self.assertEqual(r["frames"], 2)
        self.assertEqual(r["skipped_blocks"], 1)
        self.assertEqual(r["frame_crcs"][1], canvas_crc(c1))

    def test_empty_packet_emits_no_frame(self):
        w, h, bw, bh = 16, 16, 16, 16
        c0 = solid_canvas(w, h, (3, 2, 1))
        p0 = make_packet(c0, w, h, bw, bh)
        r = parse(container([p0, b"", b""]))
        self.assertEqual(r["frames"], 1)
        self.assertEqual(r["frame_crcs"], [canvas_crc(c0)])
        self.assertEqual(r["crc32"], canvas_crc(c0))

    def test_only_empty_packets(self):
        r = parse(container([b"", b""]))
        self.assertEqual(r["frames"], 0)
        self.assertEqual(r["width"], 0)
        self.assertEqual(r["height"], 0)
        self.assertEqual(r["block_sizes"], [])
        self.assertEqual(r["first_pixel_bgr"], [])
        self.assertEqual(r["frame_crcs"], [])
        self.assertEqual(r["crc32"], "00000000")

    def test_tile_traversal_order_left_to_right_top_down(self):
        w, h, bw, bh = 32, 32, 16, 16
        canvas = solid_canvas(w, h, (0, 0, 0))
        # paint each tile a distinct colour at its grid position.
        colors = [(1, 0, 0), (2, 0, 0), (3, 0, 0), (4, 0, 0)]
        for idx, color in enumerate(colors):
            x = (idx % 2) * bw
            y = (idx // 2) * bh
            for r in range(bh):
                start = ((y + r) * w + x) * 3
                canvas[start:start + bw * 3] = bytes(color) * bw
        pkt = make_packet(canvas, w, h, bw, bh)
        r = parse(container([pkt]))
        self.assertEqual(r["frame_crcs"], [canvas_crc(canvas)])
        self.assertEqual(r["first_pixel_bgr"], [1, 0, 0])

    def test_bgr_channel_order(self):
        w, h, bw, bh = 16, 16, 16, 16
        canvas = solid_canvas(w, h, (11, 22, 33))  # B, G, R
        pkt = make_packet(canvas, w, h, bw, bh)
        r = parse(container([pkt]))
        self.assertEqual(r["first_pixel_bgr"], [11, 22, 33])

    # ------------------------------------------------------------------
    # Error handling.
    # ------------------------------------------------------------------

    def test_truncated_container_header(self):
        with self.assertRaises(FlashsvError):
            parse(b"FSV1\x00")

    def test_bad_reserved_field(self):
        data = container([make_packet(solid_canvas(16, 16, (0, 0, 0)),
                                      16, 16, 16, 16)], reserved=1)
        with self.assertRaises(FlashsvError):
            parse(data)

    def test_truncated_packet_length_prefix(self):
        data = b"FSV1" + struct.pack("<HH", 0, 1) + b"\x00\x01"
        with self.assertRaises(FlashsvError):
            parse(data)

    def test_truncated_packet_payload(self):
        good = make_packet(solid_canvas(16, 16, (0, 0, 0)), 16, 16, 16, 16)
        data = b"FSV1" + struct.pack("<HH", 0, 1) + \
            struct.pack("<I", len(good) + 10) + good
        with self.assertRaises(FlashsvError):
            parse(data)

    def test_packet_shorter_than_frame_header(self):
        data = container([b"\x00\x01"])
        with self.assertRaises(FlashsvError):
            parse(data)

    def test_zero_dimensions_rejected(self):
        # ImageWidth = 0, ImageHeight = 0 -> header bytes 00 00 00 00.
        pkt = b"\x00\x00\x00\x00" + block_entry(zlib_tile(b"\x00" * 768))
        with self.assertRaises(FlashsvError):
            parse(container([pkt]))

    def test_dimension_change_rejected(self):
        c0 = solid_canvas(16, 16, (1, 1, 1))
        c1 = solid_canvas(32, 16, (2, 2, 2))
        p0 = make_packet(c0, 16, 16, 16, 16)
        p1 = make_packet(c1, 32, 16, 16, 16)
        with self.assertRaises(FlashsvError):
            parse(container([p0, p1]))

    def test_block_larger_than_frame_rejected(self):
        # 16x16 block advertised for a 8x8 frame.
        pkt = frame_header(16, 16, 8, 8) + block_entry(zlib_tile(b"\x00" * 192))
        with self.assertRaises(FlashsvError):
            parse(container([pkt]))

    def test_corrupt_zlib_rejected(self):
        good = make_packet(solid_canvas(16, 16, (0, 0, 0)), 16, 16, 16, 16)
        # Flip a byte inside the zlib stream (after the 4-byte header and
        # 2-byte block length).
        bad = bytearray(good)
        bad[10] ^= 0xFF
        with self.assertRaises(FlashsvError):
            parse(container([bytes(bad)]))

    def test_truncated_zlib_block_rejected(self):
        hdr = frame_header(16, 16, 16, 16)
        payload = zlib_tile(bytes(768))
        pkt = hdr + struct.pack(">H", len(payload)) + payload[:-5]
        with self.assertRaises(FlashsvError):
            parse(container([pkt]))

    def test_truncated_block_length_prefix_rejected(self):
        pkt = frame_header(16, 16, 16, 16) + b"\x01"
        with self.assertRaises(FlashsvError):
            parse(container([pkt]))

    def test_bad_decompressed_size_rejected(self):
        # 769 bytes is neither a whole pixel count nor a 16x16 block.
        pkt = frame_header(16, 16, 16, 16) + \
            block_entry(zlib_tile(b"\x00" * 769))
        with self.assertRaises(FlashsvError):
            parse(container([pkt]))

    def test_too_many_tile_entries_rejected(self):
        hdr = frame_header(16, 16, 16, 16)
        tile = block_entry(zlib_tile(b"\x00" * 768))
        pkt = hdr + tile * 2  # a 16x16 frame only holds one tile
        with self.assertRaises(FlashsvError):
            parse(container([pkt]))

    def test_non_bytes_input_rejected(self):
        with self.assertRaises(FlashsvError):
            parse("FSV1")  # type: ignore[arg-type]

    def test_bytearray_input_accepted(self):
        data = bytearray(container(
            [make_packet(solid_canvas(16, 16, (5, 5, 5)), 16, 16, 16, 16)]))
        r = parse(data)
        self.assertEqual(r["frames"], 1)
        self.assertEqual(r["first_pixel_bgr"], [5, 5, 5])


if __name__ == "__main__":
    unittest.main()
