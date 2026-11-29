import pathlib
import struct
import unittest
import zlib

from y41pkit.y41p import parse, Y41pError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"

HEADER_SIZE = 12
FRAME_HDR_SIZE = 4
GROUP_SIZE = 12


def _align8(value):
    return (value + 7) // 8 * 8


def encode_frame(width, height, y_plane, u_plane, v_plane, pad=0xCC):
    """Independent reference encoder (FFmpeg y41p / Bt848 layout).

    Consumes top-down 8-bit planes and emits bottom-up packed scan lines,
    each 8-pixel macro group laid out as
    ``Y0 Y1 Y2 Y3 U0 V0 Y4 Y5 Y6 Y7 U1 V1``.  Padding columns are filled
    with a distinctive sentinel so decoders must crop them explicitly.
    """
    aligned = _align8(width)
    chroma_w = (width + 3) // 4
    groups = aligned // 8
    out = bytearray()
    for src_row in range(height - 1, -1, -1):  # stored bottom-up
        for g in range(groups):
            col = g * 8
            b = bytearray([pad]) * GROUP_SIZE
            n_y = min(8, width - col)
            for k in range(min(4, n_y)):
                b[k] = y_plane[src_row * width + col + k]
            for k in range(max(0, n_y - 4)):
                b[6 + k] = y_plane[src_row * width + col + 4 + k]
            c0 = 2 * g
            if c0 < chroma_w:
                b[4] = u_plane[src_row * chroma_w + c0]
                b[5] = v_plane[src_row * chroma_w + c0]
            if c0 + 1 < chroma_w:
                b[10] = u_plane[src_row * chroma_w + c0 + 1]
                b[11] = v_plane[src_row * chroma_w + c0 + 1]
            out.extend(b)
    return bytes(out)


def build_stream(width, height, planes, reserved=0, size_delta=0,
                 truncate=0, trailer=b""):
    """Build a full .y41p container from per-frame (y, u, v) top-down planes."""
    payloads = [encode_frame(width, height, *p) for p in planes]
    head = struct.pack("<4sHHHH", b"Y41P", width, height, len(planes), reserved)
    body = bytearray()
    for pkt in payloads:
        body += struct.pack("<I", len(pkt) + size_delta)
        body += pkt
    body = body[:len(body) - truncate] if truncate else body
    return head + bytes(body) + trailer


def make_planes(width, height, n_frames):
    planes = []
    for f in range(n_frames):
        cw = (width + 3) // 4
        y = bytearray((f * 17 + r * 11 + c * 7 + 1) & 0xFF
                      for r in range(height) for c in range(width))
        u = bytearray((0x20 + f * 31 + r * 13 + c * 5) & 0xFF
                      for r in range(height) for c in range(cw))
        v = bytearray((0x80 + f * 19 + r * 7 + c * 3) & 0xFF
                      for r in range(height) for c in range(cw))
        planes.append((y, u, v))
    return planes


def crc(data):
    return "%08x" % (zlib.crc32(data) & 0xFFFFFFFF)


class SampleFileTests(unittest.TestCase):
    def test_capture_16x4(self):
        r = parse((EX / "capture_16x4.y41p").read_bytes())
        self.assertEqual(r["width"], 16)
        self.assertEqual(r["height"], 4)
        self.assertEqual(r["aligned_width"], 16)
        self.assertEqual(r["chroma_width"], 4)
        self.assertEqual(r["frames"], 1)
        # Top row is the LAST stored (bottom-up) row, group 0 at file 0x58.
        self.assertEqual(r["first_y"], [27, 23, 31, 36, 48, 62, 75, 88])
        self.assertEqual(r["y_crc32"], "65f0711a")
        self.assertEqual(r["u_crc32"], "9a89a440")
        self.assertEqual(r["v_crc32"], "b8c05092")
        self.assertEqual(r["crc32"], "db5c2919")

    def test_odd_10x3_multiframe(self):
        r = parse((EX / "odd_10x3.y41p").read_bytes())
        self.assertEqual((r["width"], r["height"]), (10, 3))
        self.assertEqual(r["aligned_width"], 16)       # padded to 8px
        self.assertEqual(r["chroma_width"], 3)         # ceil(10/4)
        self.assertEqual(r["frames"], 2)
        self.assertEqual(r["first_y"], [38, 30, 46, 43, 63, 69, 82, 95])
        self.assertEqual(r["y_crc32"], "a1aa2bad")
        self.assertEqual(r["u_crc32"], "0ae1676f")
        self.assertEqual(r["v_crc32"], "1257f35a")
        self.assertEqual(r["crc32"], "aca39de9")


class RoundTripTests(unittest.TestCase):
    def assertRoundTrips(self, width, height, n_frames):
        planes = make_planes(width, height, n_frames)
        r = parse(build_stream(width, height, planes))
        cw = (width + 3) // 4
        self.assertEqual(r["width"], width)
        self.assertEqual(r["height"], height)
        self.assertEqual(r["aligned_width"], _align8(width))
        self.assertEqual(r["chroma_width"], cw)
        self.assertEqual(r["frames"], n_frames)
        all_y = b"".join(p[0] for p in planes)
        all_u = b"".join(p[1] for p in planes)
        all_v = b"".join(p[2] for p in planes)
        # CRC equality proves bottom-up flip, macro-group unpack and
        # independent Y/U/V column cropping are all correct.
        self.assertEqual(r["y_crc32"], crc(all_y))
        self.assertEqual(r["u_crc32"], crc(all_u))
        self.assertEqual(r["v_crc32"], crc(all_v))
        self.assertEqual(r["crc32"], crc(all_y + all_u + all_v))
        self.assertEqual(r["first_y"], list(planes[0][0][:min(8, width)]))

    def test_aligned_widths(self):
        for w in (8, 16, 24):
            self.assertRoundTrips(w, 2, 1)

    def test_unaligned_boundary_widths(self):
        # 1..7 force a single padded group; 9/17 span a partially filled one.
        for w in (1, 2, 3, 4, 5, 7, 9, 10, 17):
            self.assertRoundTrips(w, 3, 2)

    def test_single_row_and_column(self):
        self.assertRoundTrips(1, 1, 1)
        self.assertRoundTrips(13, 1, 1)

    def test_multi_frame_continuity(self):
        width, height, n = 10, 3, 4
        planes = make_planes(width, height, n)
        r = parse(build_stream(width, height, planes))
        self.assertEqual(r["frames"], n)
        # Every frame contributes exactly width*height luma samples and
        # ceil(width/4)*height chroma samples, in frame order.
        self.assertEqual(sum(len(p[0]) for p in planes), width * height * n)
        self.assertEqual(r["y_crc32"],
                         crc(b"".join(p[0] for p in planes)))

    def test_bottom_up_orientation(self):
        # Rows carry unique markers; a top-down decoder would invert them.
        width, height = 8, 4
        y = bytearray(width * height)
        u = bytearray(2 * height)
        v = bytearray(2 * height)
        for row in range(height):
            for c in range(width):
                y[row * width + c] = 0x10 * (row + 1) + c
            u[row * 2] = u[row * 2 + 1] = 0x40 + row
            v[row * 2] = v[row * 2 + 1] = 0xC0 - row
        r = parse(build_stream(width, height, [(y, u, v)]))
        self.assertEqual(r["first_y"], [0x10, 0x11, 0x12, 0x13,
                                        0x14, 0x15, 0x16, 0x17])
        self.assertEqual(r["y_crc32"], crc(y))
        self.assertEqual(r["u_crc32"], crc(u))
        self.assertEqual(r["v_crc32"], crc(v))

    def test_uv_order_and_padding_crop(self):
        width, height = 9, 2  # second macro group only fills Y0 + U0/V0
        cw = 3
        y = bytearray((c * 3 + 1) & 0xFF for _ in range(height)
                      for c in range(width))
        u = bytearray((0x30 + c) for _ in range(height) for c in range(cw))
        v = bytearray((0x90 + c) for _ in range(height) for c in range(cw))
        r = parse(build_stream(width, height, [(y, u, v)]))
        # Swapped U/V or leaked 0xCC padding would change these CRCs.
        self.assertEqual(r["u_crc32"], crc(u))
        self.assertEqual(r["v_crc32"], crc(v))
        self.assertEqual(r["y_crc32"], crc(y))


class HeaderValidationTests(unittest.TestCase):
    def test_bad_magic(self):
        with self.assertRaises(Y41pError):
            parse(b"NOPE" + b"\x00" * 16)

    def test_short_header(self):
        with self.assertRaises(Y41pError):
            parse(b"Y41P" + b"\x00" * 4)

    def test_zero_dimensions(self):
        for w, h in ((0, 4), (16, 0), (0, 0)):
            with self.assertRaises(Y41pError):
                parse(struct.pack("<4sHHHH", b"Y41P", w, h, 1, 0))

    def test_nonzero_reserved(self):
        data = build_stream(8, 1, make_planes(8, 1, 1), reserved=0x0001)
        with self.assertRaises(Y41pError):
            parse(data)

    def test_non_bytes_input(self):
        with self.assertRaises(Y41pError):
            parse("Y41P-not-bytes")


class FrameBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.good = build_stream(10, 3, make_planes(10, 3, 2))

    def test_truncated_frame_header(self):
        # One frame declared, but the u32 frame-size field is missing.
        data = struct.pack("<4sHHHH", b"Y41P", 8, 1, 1, 0)
        with self.assertRaises(Y41pError):
            parse(data)

    def test_truncated_frame_payload(self):
        # Declared size stays correct while bytes are physically cut off.
        data = build_stream(10, 3, make_planes(10, 3, 1), truncate=8)
        with self.assertRaises(Y41pError):
            parse(data)

    def test_undersized_frame_below_minimum_stride(self):
        # frame_size below height * ceil(width/8) * 12 must be rejected.
        data = build_stream(10, 3, make_planes(10, 3, 1), size_delta=-12)
        with self.assertRaises(Y41pError):
            parse(data)

    def test_oversized_frame_dirty_bytes(self):
        # A frame claiming more than the exact row-stride payload hides
        # dirty padding and would desync every following frame.
        data = build_stream(10, 3, make_planes(10, 3, 2), size_delta=4)
        with self.assertRaises(Y41pError):
            parse(data)

    def test_trailing_bytes(self):
        with self.assertRaises(Y41pError):
            parse(self.good + b"\x00\x01\x02\x03")

    def test_second_frame_header_truncated(self):
        # Keep frame 0 intact, cut off everything after its payload.
        frame0 = encode_frame(10, 3, *make_planes(10, 3, 1)[0])
        data = (struct.pack("<4sHHHH", b"Y41P", 10, 3, 2, 0)
                + struct.pack("<I", len(frame0)) + frame0)
        with self.assertRaises(Y41pError):
            parse(data)

    def test_minimum_stride_is_twelve_bytes(self):
        # A one-pixel-wide frame still needs a full 12-byte macro group/row.
        data = build_stream(1, 1, make_planes(1, 1, 1))
        self.assertEqual(len(data), HEADER_SIZE + FRAME_HDR_SIZE + GROUP_SIZE)
        r = parse(data)
        self.assertEqual(r["aligned_width"], 8)
        self.assertEqual(r["chroma_width"], 1)


if __name__ == "__main__":
    unittest.main()
