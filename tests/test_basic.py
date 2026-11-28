import struct
import unittest

from cinkit.idcin import CinError, parse, build_tree, expand_palette, TOKENS

TABLES = bytes(65536)


def header(w, h, rate=0, bps=0, ch=0):
    return b"".join(v.to_bytes(4, "little") for v in (w, h, rate, bps, ch))


def single_symbol_tables(symbol):
    tables = bytearray(65536)
    for p in range(256):
        tables[p * 256 + symbol] = 1
    return bytes(tables)


def frame(command, body, palette=b""):
    out = struct.pack("<I", command)
    if command == 1:
        out += palette
    return out + struct.pack("<I", len(body)) + body


class BasicTests(unittest.TestCase):
    def test_header_only(self):
        data = header(8, 4) + TABLES
        out = parse(data)
        self.assertEqual(out["frames"], [])
        self.assertIsNone(out["audio"])
        self.assertEqual(out["ended_by"], "eof")

    def test_too_short(self):
        with self.assertRaises(CinError):
            parse(bytes(100))

    def test_end_marker_stops_parsing(self):
        data = header(4, 2) + TABLES + struct.pack("<I", 2) + b"trailing bytes"
        out = parse(data)
        self.assertEqual(out["ended_by"], "end")
        self.assertEqual(out["frames"], [])

    def test_pixel_count_prefix_and_single_symbol_frame(self):
        # A single live symbol codes with zero bits; only the u32 pixel
        # count prefix is needed in the frame body.
        tables = single_symbol_tables(7)
        body = struct.pack("<I", 4)
        data = header(2, 2) + tables + frame(0, body)
        out = parse(data)
        self.assertEqual(len(out["frames"]), 1)
        self.assertEqual(out["frames"][0]["colours"], 1)
        self.assertIsNotNone(out["frames"][0]["crc32"])

    def test_six_bit_palette_is_widened(self):
        pal = expand_palette(bytes([63, 0, 10] + [0] * 765))
        self.assertEqual(pal[0], (255, 0, (10 << 2) | (10 >> 4)))

    def test_eight_bit_palette_is_verbatim(self):
        raw = bytearray(768)
        raw[0:3] = bytes([195, 100, 255])
        pal = expand_palette(bytes(raw))
        self.assertEqual(pal[0], (195, 100, 255))

    def test_huffman_roundtrip_lsb_first_context_across_rows(self):
        # Build an order-1 model from a picture, encode LSB-first, decode back.
        picture = bytearray()
        seed = 99
        for _ in range(48):
            seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
            picture.append((seed >> 16) & 0xFF)
        freqs = [[0] * 256 for _ in range(256)]
        prev = 0
        for pix in picture:
            freqs[prev][pix] += 1
            prev = pix
        tables = bytearray(65536)
        for p in range(256):
            for s in range(256):
                tables[p * 256 + s] = min(255, freqs[p][s])
        trees = [build_tree(tables[p * 256:(p + 1) * 256]) for p in range(256)]

        def path(children, root, sym):
            stack = [(root, 0, 0)]
            while stack:
                node, bits, depth = stack.pop()
                if node < TOKENS:
                    if node == sym:
                        return bits, depth
                else:
                    z, o = children[node]
                    stack.append((z, bits, depth + 1))
                    stack.append((o, bits | (1 << depth), depth + 1))
            raise AssertionError("missing symbol")

        packed = bytearray()
        acc = nbits = 0
        prev = 0
        for pix in picture:
            children, root = trees[prev]
            bits, depth = path(children, root, pix)
            for k in range(depth):
                acc |= ((bits >> k) & 1) << nbits
                nbits += 1
                if nbits == 8:
                    packed.append(acc)
                    acc = 0
                    nbits = 0
            prev = pix
        if nbits:
            packed.append(acc)

        body = struct.pack("<I", len(picture)) + bytes(packed)
        data = header(8, 6) + bytes(tables) + frame(0, body)
        out = parse(data)
        self.assertEqual(out["frames"][0]["colours"], len(set(picture)))

    def test_tie_break_prefers_lowest_node(self):
        counts = [0] * 256
        for s in (1, 2, 3, 4, 5):
            counts[s] = 5
        nodes = [(counts[i], i) for i in range(256) if counts[i]]
        ref_children = {}
        nxt = 256
        nodes.sort()
        while len(nodes) > 1:
            a = nodes.pop(0)
            b = nodes.pop(0)
            ref_children[nxt] = (a[1], b[1])
            nodes.append((a[0] + b[0], nxt))
            nodes.sort()
            nxt += 1
        got_children, _ = build_tree(counts)
        self.assertEqual(got_children, ref_children)

    def test_audio_chunks_alternate_sizes_and_8bit_widening(self):
        rate, bps, ch = 28, 1, 1           # 2 samples/frame even, 3 odd
        tables = single_symbol_tables(7)
        body = struct.pack("<I", 2)
        data = bytearray(header(2, 1, rate, bps, ch) + tables)
        raw = bytearray()
        for fi in range(4):
            data += frame(0, body)
            ns = (rate // 14) if fi % 2 == 0 else ((rate + 13) // 14)
            chunk = bytes((20 + fi * 30 + k) & 0xFF for k in range(ns))
            data += chunk
            raw += chunk
        data += struct.pack("<I", 2)
        out = parse(bytes(data))
        self.assertEqual(out["ended_by"], "end")
        self.assertEqual(out["audio"]["samples"], len(raw))
        self.assertEqual(out["audio"]["peak"],
                         max(abs((b - 128) << 8) for b in raw))

    def test_16bit_audio_is_preserved(self):
        rate, bps, ch = 28, 2, 1
        tables = single_symbol_tables(7)
        body = struct.pack("<I", 2)
        data = bytearray(header(2, 1, rate, bps, ch) + tables)
        pcm = bytearray()
        for fi in range(2):
            data += frame(0, body)
            ns = (rate // 14) if fi % 2 == 0 else ((rate + 13) // 14)
            for k in range(ns):
                pcm += (-12000 + fi * 100 + k).to_bytes(2, "little", signed=True)
            data += pcm[-(ns * 2):]
        data += struct.pack("<I", 2)
        out = parse(bytes(data))
        self.assertEqual(out["audio"]["bits"], 16)
        self.assertEqual(out["audio"]["peak"], 12000)

    def test_truncated_frame_raises(self):
        data = header(2, 1) + TABLES + struct.pack("<I", 0) + b"\x02\x00"
        with self.assertRaises(CinError):
            parse(data)

    def test_bad_pixel_count_raises(self):
        body = struct.pack("<I", 99)
        data = header(2, 1) + TABLES + frame(0, body)
        with self.assertRaises(CinError):
            parse(data)


if __name__ == "__main__":
    unittest.main()

