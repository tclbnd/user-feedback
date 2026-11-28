import unittest

from vbkit.vb import PATTERNS, Decoder, VbError, parse


def movie(w, h, packets):
    return b"VBMOVIE\0" + w.to_bytes(2, "little") + h.to_bytes(2, "little") + len(packets).to_bytes(2, "little") \
        + b"".join(len(p).to_bytes(4, "little") + p for p in packets)


def video_packet(payload, motion=None):
    head = (0x08).to_bytes(2, "little")
    if motion is not None:
        head = (0x09).to_bytes(2, "little") \
            + motion[0].to_bytes(2, "little", signed=True) \
            + motion[1].to_bytes(2, "little", signed=True)
    chunk = (len(payload) + 4).to_bytes(4, "little") + payload
    return head + chunk


def palette_packet(start, triples):
    body = bytes([start, len(triples)]) + b"".join(bytes(t) for t in triples)
    return (0x10).to_bytes(2, "little") + (len(body) + 4).to_bytes(4, "little") + body


def decoded(dec, pkt):
    dec.packet(pkt)
    return dec.prev  # packet() swaps buffers: the rendered picture is now prev


class BasicTests(unittest.TestCase):
    def test_fill_frame(self):
        video = bytes([0xAA, 1, 2, 3, 4])
        pkt = (0x08).to_bytes(2, "little") + (len(video) + 4).to_bytes(4, "little") + video
        out = parse(movie(8, 8, [pkt]))
        self.assertEqual(out["frames"][0]["ok"], True)

    def test_bad_size(self):
        with self.assertRaises(VbError):
            parse(movie(6, 8, []))

    def test_type_byte_uses_high_nibble_first(self):
        # Type byte 0x60: block 0 is a raw block (nibble 1, bits 7:6), block 1 a
        # fill block (nibble 2, bits 5:4); the low nibbles are unused copy blocks.
        raw = bytes(range(16))
        payload = bytes([0x60, 0x00]) + raw + bytes([0x77])
        dec = Decoder(8, 4)
        pic = decoded(dec, video_packet(payload))
        self.assertEqual(bytes(pic[0:4]), raw[0:4])
        self.assertEqual(bytes(pic[4:8]), bytes([0x77]) * 4)

    def test_global_motion_vector_offsets_prev_frame(self):
        dec = Decoder(8, 4)
        decoded(dec, video_packet(bytes([0x80, 0x11])))
        # prev now holds 0x11 everywhere; two motion blocks, each shifted one more right.
        payload = bytes([0x01, 0x01, 0x02])
        pic = decoded(dec, video_packet(payload, motion=(1, 0)))
        self.assertEqual(bytes(pic[0:4]), bytes([0x11, 0x11, 0x11, 0x00]))
        # second block's source starts at prev index 5; only one 0x11 fits the row.
        self.assertEqual(bytes(pic[4:8]), bytes([0x00, 0x00, 0x00, 0x11]))

    def test_negative_motion_vector_offsets_up_left(self):
        # Two block rows; a (-1, -1) vector reaches the previous frame's upper row.
        dec = Decoder(8, 8)
        decoded(dec, video_packet(bytes([0x80, 0x22, 0x80, 0x22])))
        payload = bytes([0x01, 0x01, 0x01, 0x01])
        pic = decoded(dec, video_packet(payload, motion=(-1, -1)))
        # block 0 source starts above the frame: black, proving the negative y is used
        self.assertEqual(bytes(pic[0:4]), bytes([0x00, 0x00, 0x00, 0x00]))
        # block 4 (first block of the second row) copies the tail of the upper row
        self.assertEqual(bytes(pic[32:36]), bytes([0x00, 0x22, 0x22, 0x22]))

    def test_two_colour_pattern_is_lsb_first(self):
        # PATTERNS[5] = 0x000F: LSB-first puts the four b pixels across the top row;
        # MSB-first rotates the pattern and puts them across the bottom row.
        self.assertEqual(PATTERNS[5], 0x000F)
        # type 0xC0: first block is a pattern block, second is a copy block.
        payload = bytes([0xC0, 0x05, 0xAA, 0xBB, 0x00])
        dec = Decoder(8, 4)
        pic = decoded(dec, video_packet(payload))
        want = bytes([
            0xBB, 0xBB, 0xBB, 0xBB,
            0xAA, 0xAA, 0xAA, 0xAA,
            0xAA, 0xAA, 0xAA, 0xAA,
            0xAA, 0xAA, 0xAA, 0xAA,
        ])
        got = bytes(pic[y * 8 + x] for y in range(4) for x in range(4))
        self.assertEqual(got, want)

    def test_palette_update_includes_last_colour(self):
        dec = Decoder(8, 4)
        dec.packet(video_packet(bytes([0x80, 0x17])))  # every pixel is colour 23
        triples = [(i, i, i) for i in range(8)]
        dec.packet(palette_packet(16, triples))
        self.assertEqual(dec.pal[16], (0, 0, 0))
        self.assertEqual(dec.pal[23], (7, 7, 7))


if __name__ == "__main__":
    unittest.main()
