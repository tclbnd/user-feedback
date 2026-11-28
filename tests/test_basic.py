import unittest
import zlib

from smckit.smc import SmcError, parse


def seq(w, h, frames):
    return b"SMCSEQ\0\0" + w.to_bytes(2, "little") + h.to_bytes(2, "little") + len(frames).to_bytes(4, "little") \
        + b"".join(len(f).to_bytes(4, "little") + f for f in frames)


def frame(payload):
    return b"\0\0\0\0" + payload


def crc(pix):
    return "%08x" % zlib.crc32(bytes(pix))


class BasicTests(unittest.TestCase):
    def test_one_colour(self):
        out = parse(seq(4, 4, [frame(bytes([0x60, 0x2A]))]))
        self.assertTrue(out["frames"][0]["ok"])
        self.assertEqual(out["top"], [[42, 16]])

    def test_bad_size(self):
        with self.assertRaises(SmcError):
            parse(seq(6, 4, []))

    def test_skip_keeps_previous_frame(self):
        out = parse(seq(4, 4, [frame(bytes([0x60, 0x07])), frame(bytes([0x00]))]))
        self.assertTrue(all(f["ok"] for f in out["frames"]))
        self.assertEqual(out["frames"][0]["crc32"], out["frames"][1]["crc32"])
        self.assertEqual(out["top"], [[7, 16]])

    def test_long_count_includes_count_byte_plus_one(self):
        # 0x70 with count byte 3 paints 1 + 3 = 4 one-colour blocks.
        out = parse(seq(16, 4, [frame(bytes([0x70, 0x03, 0x2A]))]))
        self.assertTrue(out["frames"][0]["ok"])
        self.assertEqual(out["top"], [[42, 64]])

    def test_two_colour_pixel_order(self):
        # flags 0x8000: only the first pixel takes the second colour.
        out = parse(seq(4, 4, [frame(bytes([0x80, 1, 2, 0x80, 0x00]))]))
        self.assertTrue(out["frames"][0]["ok"])
        pix = bytearray([1] * 16)
        pix[0] = 2
        self.assertEqual(out["frames"][0]["crc32"], crc(pix))

    def test_four_colour_pixel_order(self):
        # flags 0x40000000: only the first pixel takes colour index 1.
        out = parse(seq(4, 4, [frame(bytes([0xA0, 1, 2, 3, 4, 0x40, 0, 0, 0]))]))
        self.assertTrue(out["frames"][0]["ok"])
        pix = bytearray([1] * 16)
        pix[0] = 2
        self.assertEqual(out["frames"][0]["crc32"], crc(pix))

    def test_eight_colour(self):
        # 8 colours, 48 flag bits: first pixel index 7, the rest index 0.
        flags = (7 << 45).to_bytes(6, "big")
        out = parse(seq(4, 4, [frame(bytes([0xC0]) + bytes(range(1, 9)) + flags)]))
        self.assertTrue(out["frames"][0]["ok"])
        pix = bytearray([1] * 16)
        pix[0] = 8
        self.assertEqual(out["frames"][0]["crc32"], crc(pix))

    def test_cached_colour_tables(self):
        # Frame 0 stores a pair, a quad and an octet; frame 1 reuses them
        # by table index and must reproduce the same picture.
        blocks = bytes([0x80, 5, 6, 0xFF, 0xFF])          # pair[0], block of 6
        blocks += bytes([0xA0, 7, 8, 9, 10, 0, 0, 0, 0])  # quad[0], block of 7
        blocks += bytes([0xC0]) + bytes(range(11, 19)) + bytes(6)  # octet[0], block of 11
        blocks += bytes([0x60, 20])                       # one-colour block
        f0 = frame(blocks)
        f1 = frame(bytes([0x90, 0, 0xFF, 0xFF, 0xB0, 0, 0, 0, 0, 0, 0xD0, 0]) + bytes(6) + bytes([0x60, 20]))
        out = parse(seq(16, 4, [f0, f1]))
        self.assertTrue(all(f["ok"] for f in out["frames"]))
        self.assertEqual(out["frames"][0]["crc32"], out["frames"][1]["crc32"])

    def test_repeat_pair_order(self):
        # Blocks 0,1 are colours 1,2; the repeated pair must come out as 1,2.
        out = parse(seq(16, 4, [frame(bytes([0x60, 1, 0x60, 2, 0x40]))]))
        self.assertTrue(out["frames"][0]["ok"])
        row = bytes([1] * 4 + [2] * 4) * 2
        self.assertEqual(out["frames"][0]["crc32"], crc(bytearray(row * 4)))


if __name__ == "__main__":
    unittest.main()
