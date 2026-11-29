import os
import struct
import unittest
import zlib

from vblekit.vble import VbleError, decode_frame, parse


def pack(w, h, pkts):
    return (b"VBLESEQ0" + struct.pack("<HHH", w, h, len(pkts))
            + b"".join(struct.pack("<I", len(p)) + p for p in pkts))


def pack_bits(bits):
    """Pack 0/1 bits little-endian (first bit -> LSB of first byte)."""
    out = bytearray()
    for i in range(0, len(bits), 8):
        byte = 0
        for shift, bit in enumerate(bits[i:i + 8]):
            byte |= (bit & 1) << shift
        out.append(byte)
    return bytes(out)


def unary(n):
    return [0] * n + [1]


def zz_encode(res):
    return 2 * res if res >= 0 else -2 * res - 1


def encode_packet(planes, w, h, version=1):
    """Encode planes (Y, U, V as flat lists) into a VBLE packet."""
    residuals = []
    for plane, pw, ph in ((planes[0], w, h),
                          (planes[1], w // 2, h // 2),
                          (planes[2], w // 2, h // 2)):
        for y in range(ph):
            if y == 0:
                left = 0
                for x in range(pw):
                    px = plane[y * pw + x]
                    residuals.append((px - left + 128) % 256 - 128)
                    left = px
            else:
                left = left_top = plane[(y - 1) * pw]
                for x in range(pw):
                    above = plane[(y - 1) * pw + x]
                    if left_top >= max(left, above):
                        pred = min(left, above)
                    elif left_top <= min(left, above):
                        pred = max(left, above)
                    else:
                        pred = left + above - left_top
                    px = plane[y * pw + x]
                    residuals.append((px - pred + 128) % 256 - 128)
                    left_top = above
                    left = px
    values = [zz_encode(r) for r in residuals]
    lengths = [v.bit_length() for v in values]
    bits = []
    for n in lengths:
        bits += unary(n)
    for v, n in zip(values, lengths):
        bits += [(v >> i) & 1 for i in range(n)]
    return struct.pack("<I", version) + pack_bits(bits)


def crc_of(*planes):
    return "%08x" % zlib.crc32(b"".join(bytes(p) for p in planes))


class BasicTests(unittest.TestCase):
    def test_all_zero_frame(self):
        # 2x2 YUV420P = 4+1+1 = 6 pixels, 6 one-bits -> 0x3F (or 0xFF)
        pkt = struct.pack("<I", 1) + bytes([0xFF])
        out = parse(pack(2, 2, [pkt]))
        self.assertTrue(out["frames"][0]["ok"])
        self.assertEqual(out["frames"][0]["crc32"], "%08x" % zlib.crc32(bytes(6)))

    def test_bad_magic(self):
        with self.assertRaises(VbleError):
            parse(b"NOTVBLE!" + bytes(16))


class BitstreamTests(unittest.TestCase):
    def test_lsb_first_bit_order(self):
        # length 1 -> bits 0,1 ; value 0b10 read LSB-first from bits 0,1
        # 2x2 frame: first symbol length 2, value bits 0,1 read
        # LSB-first -> value 2 -> zigzag -> residual +1; the remaining
        # five symbols have length 0.  All lengths come first, then
        # all values.
        bits = unary(2) + unary(0) * 5 + [0, 1]
        pkt = struct.pack("<I", 1) + pack_bits(bits)
        frame = decode_frame(pkt, 2, 2)
        # Y row0: pixels [1, 1]; row1 median -> [1, 1]; U=V=0
        self.assertEqual(frame["crc32"], crc_of([1, 1, 1, 1], [0], [0]))

    def test_length_escape_eight(self):
        # length 8 is coded as eight 0 bits then a 1 bit; the 8 value
        # bits follow after the whole length table
        bits = unary(8) + unary(0) * 5 + [0] * 8
        pkt = struct.pack("<I", 1) + pack_bits(bits)
        frame = decode_frame(pkt, 2, 2)
        self.assertEqual(frame["crc32"], crc_of([0, 0, 0, 0], [0], [0]))

    def test_length_out_of_range(self):
        # nine 0 bits: longer than the maximum length of 8
        pkt = struct.pack("<I", 1) + bytes([0x00, 0x00, 0x00])
        with self.assertRaises(VbleError):
            decode_frame(pkt, 2, 2)

    def test_truncated_bitstream(self):
        pkt = struct.pack("<I", 1)  # no body at all
        with self.assertRaises(VbleError):
            decode_frame(pkt, 2, 2)

    def test_remaining_bits_check(self):
        # six lengths: 8,0,0,0,0,0 -> 14 unary bits, but no room for
        # the 8 value bits the first length promises
        bits = unary(8) + unary(0) * 5
        pkt = struct.pack("<I", 1) + pack_bits(bits)
        with self.assertRaises(VbleError):
            decode_frame(pkt, 2, 2)

    def test_packet_too_small(self):
        with self.assertRaises(VbleError):
            decode_frame(b"\x01\x00", 2, 2)


class PredictionTests(unittest.TestCase):
    def test_first_row_left_prediction(self):
        # Y row0 residuals [10, 10, 10, 10] -> pixels [10, 20, 30, 40]
        y = [10, 20, 30, 40, 10, 20, 30, 40]  # row1 identical to row0
        u = [7, 7]      # 2x1 chroma for a 4x2 frame
        v = [200, 200]
        pkt = encode_packet([y, u, v], 4, 2)
        frame = decode_frame(pkt, 4, 2)
        self.assertEqual(frame["crc32"], crc_of(y, u, v))

    def test_median_prediction(self):
        # Craft residuals by hand: Y row0 [5, 5] -> pixels [5, 10].
        # Row1 residuals [3, -2]: first pixel predicted from above (5),
        # second from median(left=8, above=10, above-left=5) = 10.
        residuals = [5, 5, 3, -2, 0, 0]  # Y then U(1x1) then V(1x1)
        values = [zz_encode(r) for r in residuals]
        bits = []
        for v in values:
            bits += unary(v.bit_length())
        for v in values:
            bits += [(v >> i) & 1 for i in range(v.bit_length())]
        pkt = struct.pack("<I", 1) + pack_bits(bits)
        frame = decode_frame(pkt, 2, 2)
        self.assertEqual(frame["crc32"], crc_of([5, 10, 8, 8], [0], [0]))

    def test_row_start_state_reset(self):
        # 4x4 luma: each row starts fresh from the pixel above, so an
        # all-zero residual stream reproduces row0 on every row.
        y = [1, 2, 3, 4] * 4
        u = [9, 8, 7, 6]
        v = [0, 255, 0, 255]
        pkt = encode_packet([y, u, v], 4, 4)
        frame = decode_frame(pkt, 4, 4)
        self.assertEqual(frame["crc32"], crc_of(y, u, v))

    def test_roundtrip_noisy_planes(self):
        # Pseudo-random but deterministic planes, full residual range.
        state = 12345

        def rnd():
            nonlocal state
            state = (state * 1103515245 + 12345) & 0x7FFFFFFF
            return state % 256

        y = [rnd() for _ in range(16)]
        u = [rnd() for _ in range(4)]
        v = [rnd() for _ in range(4)]
        pkt = encode_packet([y, u, v], 4, 4, version=3)
        frame = decode_frame(pkt, 4, 4)
        self.assertEqual(frame["version"], 3)
        self.assertEqual(frame["crc32"], crc_of(y, u, v))


class ParseTests(unittest.TestCase):
    def test_multi_frame_stream(self):
        y1 = [0, 0, 0, 0]
        u1 = [0]
        v1 = [0]
        y2 = [255, 0, 0, 255]
        u2 = [128]
        v2 = [64]
        pkts = [encode_packet([y1, u1, v1], 2, 2, version=1),
                encode_packet([y2, u2, v2], 2, 2, version=2)]
        out = parse(pack(2, 2, pkts))
        self.assertEqual(out["width"], 2)
        self.assertEqual(out["height"], 2)
        self.assertEqual(len(out["frames"]), 2)
        self.assertEqual(out["frames"][0]["version"], 1)
        self.assertEqual(out["frames"][1]["version"], 2)
        self.assertEqual(out["frames"][0]["crc32"], crc_of(y1, u1, v1))
        self.assertEqual(out["frames"][1]["crc32"], crc_of(y2, u2, v2))

    def test_bad_frame_reported_not_raised(self):
        good = encode_packet([[0, 0, 0, 0], [0], [0]], 2, 2)
        bad = struct.pack("<I", 1) + bytes(3)  # length out of range
        out = parse(pack(2, 2, [good, bad]))
        self.assertTrue(out["frames"][0]["ok"])
        self.assertFalse(out["frames"][1]["ok"])
        self.assertIsNone(out["frames"][1]["version"])

    def test_invalid_dimensions(self):
        for w, h in ((3, 2), (2, 3), (0, 2), (2, 0)):
            with self.assertRaises(VbleError):
                parse(b"VBLESEQ0" + struct.pack("<HHH", w, h, 0))

    def test_truncated_frame_table(self):
        with self.assertRaises(VbleError):
            parse(b"VBLESEQ0" + struct.pack("<HHH", 2, 2, 1) + b"\x05")

    def test_truncated_frame_payload(self):
        data = (b"VBLESEQ0" + struct.pack("<HHH", 2, 2, 1)
                + struct.pack("<I", 10) + b"\x01\x00")
        with self.assertRaises(VbleError):
            parse(data)


class ExampleTests(unittest.TestCase):
    def test_examples_decode(self):
        base = os.path.join(os.path.dirname(__file__), os.pardir, "examples")
        for name, nframes in (("grad_frame.vble", 1), ("multi_clip.vble", 2)):
            with open(os.path.join(base, name), "rb") as fh:
                out = parse(fh.read())
            self.assertEqual(len(out["frames"]), nframes)
            for frame in out["frames"]:
                self.assertTrue(frame["ok"], name)
                self.assertEqual(frame["version"], 1)
                self.assertRegex(frame["crc32"], r"^[0-9a-f]{8}$")


if __name__ == "__main__":
    unittest.main()
