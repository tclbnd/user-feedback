import os
import struct
import unittest

from frapskit.fraps import (
    CHROMA_BIAS,
    FLAG_EXTENDED,
    FLAG_REPEAT,
    FrapsError,
    _build_huff_tree,
    _decode_huff_plane,
    _swap_32bit_words,
    decode_frame,
    parse,
)

EXAMPLES_DIR = os.path.join(os.path.dirname(__file__), "..", "examples")


def _huff_plane(symbols):
    """Build a valid Fraps Huffman plane for the given residual symbols."""
    counts = [0] * 256
    for sym in symbols:
        counts[sym] += 1
    trie = _build_huff_tree(counts)
    codes = {}
    stack = [(trie, "")]
    while stack:
        node, bits = stack.pop()
        if isinstance(node, dict):
            stack.append((node[1], bits + "1"))
            stack.append((node[0], bits + "0"))
        else:
            codes[node] = bits
    bitstr = "".join(codes[s] for s in symbols)
    bitstr += "0" * ((-len(bitstr)) % 8)
    # The decoder reverses each 32 bit word before reading, so pre-swap.
    raw = bytearray(int(bitstr[i:i + 8], 2)
                    for i in range(0, len(bitstr), 8))
    raw = bytearray(_swap_32bit_words(bytes(raw)))
    return struct.pack("<256I", *counts) + bytes(raw)


def _huff_packet(version, planes, flags=0):
    """Assemble a v2+ frame packet from three encoded plane blobs."""
    header = struct.pack("<I", version | flags)
    body = bytearray(b"FPSx")
    offsets = []
    cursor = 16
    for plane in planes:
        offsets.append(cursor)
        cursor += len(plane)
    body += struct.pack("<III", *offsets)
    for plane in planes:
        body += plane
    if flags & FLAG_EXTENDED:
        return header + b"\x00\x00\x00\x00" + bytes(body)
    return header + bytes(body)


def _container(width, height, packets):
    out = bytearray(b"FRAPS000")
    out += struct.pack("<HHH", width, height, len(packets))
    for pkt in packets:
        out += struct.pack("<I", len(pkt))
        out += pkt
    return bytes(out)


class HeaderTests(unittest.TestCase):
    def test_bad_magic(self):
        with self.assertRaises(FrapsError):
            parse(b"NOTFRAP!" + bytes(16))

    def test_short_container(self):
        with self.assertRaises(FrapsError):
            parse(b"FRAPS000" + b"\x00\x00")

    def test_zero_dimensions(self):
        data = b"FRAPS000" + struct.pack("<HHH", 0, 4, 0)
        with self.assertRaises(FrapsError):
            parse(data)

    def test_frame_table_truncated(self):
        data = b"FRAPS000" + struct.pack("<HHH", 2, 2, 1) + b"\x10\x00"
        with self.assertRaises(FrapsError):
            parse(data)

    def test_frame_payload_truncated(self):
        data = b"FRAPS000" + struct.pack("<HHH", 2, 2, 1) + struct.pack(
            "<I", 16) + b"\x00" * 8
        with self.assertRaises(FrapsError):
            parse(data)

    def test_unsupported_version_is_recorded_not_raised(self):
        pkt = struct.pack("<I", 9) + bytes(12)
        out = parse(_container(2, 2, [pkt]))
        frame = out["frames"][0]
        self.assertFalse(frame["ok"])
        self.assertFalse(frame["emitted"])

    def test_packet_too_short(self):
        with self.assertRaises(FrapsError):
            decode_frame(b"\x02\x00", 4, 4)


class HuffmanTests(unittest.TestCase):
    def test_word_swap_helper(self):
        self.assertEqual(_swap_32bit_words(b"\x01\x02\x03\x04\x05\x06\x07\x08"),
                         b"\x04\x03\x02\x01\x08\x07\x06\x05")
        # Swapping twice restores the original bytes.
        raw = bytes(range(12))
        self.assertEqual(_swap_32bit_words(_swap_32bit_words(raw)), raw)

    def test_word_swap_is_required(self):
        # Residuals: row 0 absolute, later rows are per-column deltas
        # against the row above.
        residuals = [7, 26, 45, 64, 76, 76, 76, 76,
                     76, 76, 76, 76, 76, 76, 76, 76]
        blob = _huff_plane(residuals)
        expected = []
        for row in range(4):
            for col in range(4):
                r = residuals[row * 4 + col]
                if row == 0:
                    expected.append(r)
                else:
                    expected.append((expected[(row - 1) * 4 + col] + r)
                                    & 0xFF)
        self.assertEqual(list(_decode_huff_plane(blob, 4, 4)), expected)
        # The raw (un-swapped) bitstream cannot be decoded cleanly.
        raw_stream = blob[:1024] + _swap_32bit_words(blob[1024:])
        with self.assertRaises(FrapsError):
            _decode_huff_plane(raw_stream, 4, 4)

    def test_real_game_v2_bitstream_requires_swap(self):
        path = os.path.join(EXAMPLES_DIR, "game_v2.fraps")
        with open(path, "rb") as fh:
            data = fh.read()
        size = struct.unpack_from("<I", data, 14)[0]
        body = data[22:18 + size]
        offs = [struct.unpack_from("<I", body, 4 + i * 4)[0]
                for i in range(3)]
        plane = body[offs[0]:offs[1]]
        counts = struct.unpack_from("<256I", plane, 0)
        trie = _build_huff_tree(counts)

        def read_raw(buf):
            node, bp = trie, 0
            total = len(buf) * 8
            for _ in range(16):
                while isinstance(node, dict):
                    if bp >= total:
                        raise FrapsError("truncated")
                    bit = (buf[bp >> 3] >> (7 - (bp & 7))) & 1
                    bp += 1
                    node = node[bit]
                node = trie
        with self.assertRaises(FrapsError):
            read_raw(plane[1024:])  # un-swapped bytes as stored on disk
        read_raw(_swap_32bit_words(plane[1024:]))  # swapped: all 16 symbols

    def test_delta_rows_accumulate(self):
        syms = [10, 20, 20, 20]  # row0 absolute, row1 deltas
        blob = _huff_plane(syms)
        self.assertEqual(list(_decode_huff_plane(blob, 2, 2)),
                         [10, 20, 30, 40])

    def test_chroma_first_row_bias(self):
        blob = _huff_plane([5])
        no_bias = _decode_huff_plane(blob, 1, 1, 0)
        biased = _decode_huff_plane(blob, 1, 1, CHROMA_BIAS)
        self.assertEqual(no_bias[0], 5)
        self.assertEqual(biased[0], 5 + CHROMA_BIAS)

    def test_truncated_plane_raises(self):
        blob = _huff_plane([1, 2, 3, 4])
        # No bitstream bytes at all.
        with self.assertRaises(FrapsError):
            _decode_huff_plane(blob[:1024], 2, 2)
        # A bitstream shorter than the number of symbols must run dry.
        with self.assertRaises(FrapsError):
            _decode_huff_plane(blob[:1024] + b"\x00", 4, 4)

    def test_empty_huffman_table_raises(self):
        blob = struct.pack("<256I", *([0] * 256)) + b"\x00" * 4
        with self.assertRaises(FrapsError):
            _decode_huff_plane(blob, 1, 1)

    def test_corrupt_bitstream_is_recorded_not_escaped(self):
        # A plane whose bitstream cannot satisfy all symbols must surface
        # as a failed frame record instead of an uncaught exception.
        counts = [0] * 256
        counts[1] = counts[2] = 2
        plane = struct.pack("<256I", *counts)  # no bitstream bytes at all
        psize = len(plane)
        pkt = (struct.pack("<I", 2) + b"FPSx"
               + struct.pack("<III", 16, 16 + psize, 16 + 2 * psize)
               + plane * 3)
        out = parse(_container(2, 2, [pkt]))
        self.assertFalse(out["frames"][0]["ok"])


class Version2YuvTests(unittest.TestCase):
    def _packet(self, version):
        y = _huff_plane([10, 20, 20, 20])          # -> 10,20,30,40
        u = _huff_plane([5])                        # -> 133 with bias
        v = _huff_plane([2])                        # -> 130 with bias
        return _huff_packet(version, [y, u, v])

    def test_v2_decodes_yuv420_with_chroma_bias(self):
        frame = decode_frame(self._packet(2), 2, 2)
        self.assertTrue(frame["ok"])
        self.assertTrue(frame["emitted"])
        self.assertEqual(frame["fmt"], "yuv420")
        self.assertEqual(frame["version"], 2)

    def test_v4_shares_v2_path(self):
        self.assertEqual(decode_frame(self._packet(4), 2, 2)["crc32"],
                         decode_frame(self._packet(2), 2, 2)["crc32"])

    def test_odd_dimensions_rejected(self):
        with self.assertRaises(FrapsError):
            decode_frame(self._packet(2), 3, 2)

    def test_bad_plane_offsets_rejected(self):
        y = _huff_plane([1, 2, 3, 4])
        pkt = struct.pack("<I", 2) + b"FPSx" + struct.pack(
            "<III", 16, 16, 16) + y * 3
        with self.assertRaises(FrapsError):
            decode_frame(pkt, 2, 2)

    def test_missing_fps_tag_rejected(self):
        pkt = struct.pack("<I", 2) + b"NOPE" + b"\x00" * 12
        with self.assertRaises(FrapsError):
            decode_frame(pkt, 2, 2)


class Version5BgrTests(unittest.TestCase):
    def _packet(self, version, flags=0):
        # G: row0 = 10, 20 ; row1 residual 5, 5  -> row1 G = 15, 25
        g = _huff_plane([10, 20, 5, 5])
        # B-G = -2 (254) everywhere ; R-G = +3 everywhere
        b_delta = _huff_plane([254, 254, 254, 254])
        r_delta = _huff_plane([3, 3, 3, 3])
        return _huff_packet(version, [b_delta, g, r_delta], flags)

    def test_v5_flips_and_reconstructs_green(self):
        frame = decode_frame(self._packet(5), 2, 2)
        self.assertEqual(frame["fmt"], "bgr24")
        self.assertEqual(frame["version"], 5)
        self.assertTrue(frame["ok"])

    def test_v5_extended_header_bit30(self):
        plain = decode_frame(self._packet(5), 2, 2)
        extended = decode_frame(
            self._packet(5, FLAG_EXTENDED), 2, 2)
        self.assertEqual(plain["crc32"], extended["crc32"])

    def test_v3_shares_v5_path(self):
        self.assertEqual(decode_frame(self._packet(3), 2, 2)["crc32"],
                         decode_frame(self._packet(5), 2, 2)["crc32"])

    def test_pixel_values_flip_and_channel_math(self):
        # Design the final (top-down) BGR image first, then derive the
        # bottom-up per-column residuals the codec stores.
        top = [(13, 15, 18), (23, 25, 28)]
        bottom = [(8, 10, 13), (18, 20, 23)]
        stored = [bottom, top]  # framebuffer order is bottom up

        def col_residuals(kind):
            res = []
            for ri, row in enumerate(stored):
                for ci, (b, g, r) in enumerate(row):
                    if kind == "g":
                        cur, prev = g, 0 if ri == 0 else stored[ri - 1][ci][1]
                    else:
                        cur = (r if kind == "r" else b) - g
                        if ri == 0:
                            prev = 0
                        else:
                            pb, pg, pr = stored[ri - 1][ci]
                            prev = (pr if kind == "r" else pb) - pg
                    res.append((cur - prev) & 0xFF)
            return res

        pkt = _huff_packet(5, [
            _huff_plane(col_residuals("b")),
            _huff_plane(col_residuals("g")),
            _huff_plane(col_residuals("r")),
        ])
        out = parse(_container(2, 2, [pkt]))
        self.assertTrue(out["frames"][0]["ok"])
        expected = bytearray()
        for b, g, r in top + bottom:  # flipped back to top-down order
            expected += bytes([b, g, r])
        import zlib
        self.assertEqual(out["frames"][0]["crc32"],
                         "%08x" % zlib.crc32(expected))


class Version0Tests(unittest.TestCase):
    def test_reordered_yuv420(self):
        w, h = 4, 2
        y = bytes(range(8))
        chroma = bytes([10, 11, 12, 13])  # U0,V0,U1,V1 one macroblock row
        pkt = struct.pack("<I", 0) + y + chroma
        frame = decode_frame(pkt, w, h)
        self.assertEqual(frame["fmt"], "yuv420")
        self.assertEqual(frame["version"], 0)
        self.assertTrue(frame["emitted"])
        import zlib
        expect = y + bytes([10, 12]) + bytes([11, 13])
        self.assertEqual(frame["crc32"], "%08x" % zlib.crc32(expect))

    def test_bad_size_rejected(self):
        pkt = struct.pack("<I", 0) + bytes(10)
        with self.assertRaises(FrapsError):
            decode_frame(pkt, 4, 2)

    def test_odd_dimensions_rejected(self):
        pkt = struct.pack("<I", 0) + bytes(6)
        with self.assertRaises(FrapsError):
            decode_frame(pkt, 3, 2)


class Version1Tests(unittest.TestCase):
    def test_pal8_indices(self):
        idx = bytes([3, 1, 4, 1])
        pkt = struct.pack("<I", 1) + idx
        frame = decode_frame(pkt, 2, 2)
        self.assertEqual(frame["fmt"], "pal8")
        self.assertEqual(frame["version"], 1)
        import zlib
        self.assertEqual(frame["crc32"], "%08x" % zlib.crc32(idx))

    def test_bad_size_rejected(self):
        pkt = struct.pack("<I", 1) + bytes([0, 0, 0])
        with self.assertRaises(FrapsError):
            decode_frame(pkt, 2, 2)


class NonEmittedFrameTests(unittest.TestCase):
    def test_8byte_skip_frame(self):
        pkt = struct.pack("<I", 2) + b"\x00" * 4
        frame = decode_frame(pkt, 4, 4)
        self.assertTrue(frame["ok"])
        self.assertFalse(frame["emitted"])
        self.assertEqual(frame["version"], 2)
        self.assertIsNone(frame["fmt"])
        self.assertIsNone(frame["crc32"])

    def test_bit31_repeat_frame(self):
        pkt = struct.pack("<I", 5 | FLAG_REPEAT) + b"\x00" * 20
        frame = decode_frame(pkt, 4, 4)
        self.assertTrue(frame["ok"])
        self.assertFalse(frame["emitted"])
        self.assertEqual(frame["version"], 5)

    def test_skip_and_repeat_inside_container(self):
        skip = struct.pack("<I", 2) + b"\x00" * 4
        repeat = struct.pack("<I", 3 | FLAG_REPEAT) + b"\x00" * 16
        out = parse(_container(4, 4, [skip, repeat]))
        self.assertEqual([f["emitted"] for f in out["frames"]],
                         [False, False])
        self.assertTrue(all(f["ok"] for f in out["frames"]))


class ExampleFileTests(unittest.TestCase):
    def test_game_v2(self):
        with open(os.path.join(EXAMPLES_DIR, "game_v2.fraps"), "rb") as fh:
            out = parse(fh.read())
        self.assertEqual((out["width"], out["height"]), (4, 4))
        emitted, skipped = out["frames"]
        self.assertTrue(emitted["ok"])
        self.assertEqual(emitted["version"], 2)
        self.assertEqual(emitted["fmt"], "yuv420")
        self.assertEqual(emitted["crc32"], "9dda2eab")
        self.assertTrue(skipped["ok"])
        self.assertFalse(skipped["emitted"])

    def test_game_v5(self):
        with open(os.path.join(EXAMPLES_DIR, "game_v5.fraps"), "rb") as fh:
            out = parse(fh.read())
        self.assertEqual((out["width"], out["height"]), (4, 3))
        (frame,) = out["frames"]
        self.assertTrue(frame["ok"])
        self.assertTrue(frame["emitted"])
        self.assertEqual(frame["version"], 5)
        self.assertEqual(frame["fmt"], "bgr24")
        self.assertEqual(frame["crc32"], "fe1cf913")


if __name__ == "__main__":
    unittest.main()
