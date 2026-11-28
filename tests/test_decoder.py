import unittest
import zlib

from jvkit.jv import Bits, block, parse


def movie(w, h, packets):
    return (b"JVMOVIE\0" + w.to_bytes(2, "little") + h.to_bytes(2, "little")
            + len(packets).to_bytes(2, "little")
            + b"".join(len(p).to_bytes(4, "little") + p for p in packets))


class BitWriter:
    def __init__(self):
        self.buf = []

    def put(self, value, n):
        for k in range(n - 1, -1, -1):
            if not self.buf or self.buf[-1][1] == 8:
                self.buf.append([0, 0])
            self.buf[-1][0] = (self.buf[-1][0] << 1) | ((value >> k) & 1)
            self.buf[-1][1] += 1
        return self

    def bytes(self):
        return bytes(b[0] << (8 - b[1]) for b in self.buf)


def solid_packet(color, palette=None):
    v = BitWriter().put(1, 2).put(color, 8).bytes()
    return len(v).to_bytes(4, "little") + b"\x00" + v + (palette or b"")


def palette_packet(pal):
    return (0).to_bytes(4, "little") + b"\x00" + pal


def gray_palette():
    out = bytearray()
    for idx in range(256):
        v6 = idx % 64
        out += bytes([v6, v6, v6])
    return bytes(out)


class TwoColourOrderTests(unittest.TestCase):
    def test_8x8_mask_is_flipped_whole(self):
        # Stored mask rows carry a single 1 that walks 00000001 .. 10000000.
        # The player shows the block vertically flipped, so it must render as
        # a top-left to bottom-right diagonal.
        w = BitWriter().put(2, 2).put(0, 8).put(255, 8)
        for row in (0b00000001, 0b00000010, 0b00000100, 0b00001000,
                    0b00010000, 0b00100000, 0b01000000, 0b10000000):
            w.put(row, 8)
        g = Bits(w.bytes())
        pic = bytearray(64)
        block(g, pic, 8, 0, 0, 8)
        for j in range(8):
            self.assertEqual(pic[j * 8 + j], 255)
            self.assertEqual(
                [pic[j * 8 + i] for i in range(8) if i != j], [0] * 7)

    def test_4x4_mask_halves_are_swapped(self):
        # op3 split, TL child is two-colour with its top two mask rows set.
        # After the half swap the rendered TL's top rows show colour A (10)
        # and its bottom rows colour B (20).
        w = BitWriter().put(3, 2).put(2, 2).put(10, 8).put(20, 8)
        for row in (0b1111, 0b1111, 0b0000, 0b0000):
            w.put(row, 4)
        for _ in range(3):
            w.put(1, 2).put(7, 8)
        g = Bits(w.bytes())
        pic = bytearray(64)
        block(g, pic, 8, 0, 0, 8)
        for j in (0, 1):
            self.assertEqual(pic[j * 8:j * 8 + 4], bytes([10] * 4))
        for j in (2, 3):
            self.assertEqual(pic[j * 8:j * 8 + 4], bytes([20] * 4))
        # the other three children are solid 7
        for j in range(4):
            self.assertEqual(pic[j * 8 + 4:j * 8 + 8], bytes([7] * 4))
        for j in range(4, 8):
            self.assertEqual(pic[j * 8:j * 8 + 8], bytes([7] * 8))


class SkipAndPaletteTests(unittest.TestCase):
    def test_skip_block_keeps_previous_frame(self):
        pic = bytearray([9] * 64)
        block(Bits(bytes([0b00000000])), pic, 8, 0, 0, 8)
        self.assertEqual(set(pic), {9})

    def test_delta_packet_preserves_untouched_area(self):
        # First frame fills everything with 9 (and installs a palette); the
        # second frame only repaints the first 8x8 block solid, the other
        # three blocks are op0 skips and must keep colour 9.
        first = BitWriter()
        for _ in range(4):
            first.put(1, 2).put(9, 8)
        second = BitWriter()
        second.put(1, 2).put(4, 8)
        for _ in range(3):
            second.put(0, 2)
        p1 = (len(first.bytes()).to_bytes(4, "little") + b"\x00"
              + first.bytes() + gray_palette())
        p2 = len(second.bytes()).to_bytes(4, "little") + b"\x00" + second.bytes()
        out = parse(movie(16, 8, [p1, p2]))
        self.assertEqual(len(out["frames"]), 2)
        # Two 8x8 blocks side by side: left repainted to 4, right keeps 9.
        expected = bytearray()
        for j in range(8):
            expected += bytes([4] * 8) + bytes([9] * 8)
        rgb = b"".join(
            bytes(((v % 64) << 2) | ((v % 64) >> 4) for _ in range(3))
            for v in expected)
        self.assertEqual(out["frames"][1]["crc32"],
                         "%08x" % zlib.crc32(rgb))

    def test_palette_only_packet_emits_no_frame(self):
        out = parse(movie(8, 8, [
            solid_packet(5, gray_palette()),
            palette_packet(gray_palette()),
        ]))
        self.assertEqual(len(out["frames"]), 1)
        self.assertTrue(out["frames"][0]["ok"])

    def test_palette_6bit_expansion(self):
        out = parse(movie(8, 8, [solid_packet(63, gray_palette())]))
        rgb63 = (63 << 2) | (63 >> 4)
        self.assertEqual(rgb63, 255)  # full scale is reachable
        expected = zlib.crc32(bytes([rgb63, rgb63, rgb63]) * 64)
        self.assertEqual(out["frames"][0]["crc32"], "%08x" % expected)

    def test_audio_typed_packet_is_damaged_frame_not_crash(self):
        # type 2 carries no picture; it must surface as ok=false, not raise
        pkt = (1).to_bytes(4, "little") + b"\x02\x11"
        out = parse(movie(8, 8, [pkt]))
        self.assertEqual(out["frames"], [{"ok": False, "crc32": None}])


if __name__ == "__main__":
    unittest.main()
