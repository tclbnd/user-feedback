import struct
import unittest
import zlib

from kgvkit.kgv import five, parse


def pack(frames):
    out = b"KGV1PACK" + struct.pack("<H", len(frames))
    for f in frames:
        out += struct.pack("<I", len(f)) + f
    return out


def word(v):
    return struct.pack("<H", v)


def frame0_8x8(pixels):
    # 8x8 picture: dimension bytes 0,0 -> (0+1)*8 each
    assert len(pixels) == 64
    return bytes((0, 0)) + b"".join(word(p) for p in pixels)


def rgb_crc(pixels555):
    img = b"".join(
        bytes((five(v >> 10 & 31), five(v >> 5 & 31), five(v & 31)))
        for v in pixels555
    )
    return "%08x" % zlib.crc32(img)


class DecodeTests(unittest.TestCase):
    def test_dimensions_are_block_count_plus_one(self):
        # Header byte 0 means one 8-pixel block, i.e. 8 pixels, not zero.
        out = parse(pack([frame0_8x8([0] * 64)]))
        fr = out["frames"][0]
        self.assertEqual(fr["state"], "decoded")
        self.assertEqual((fr["width"], fr["height"]), (8, 8))

    def test_widening_repeats_top_bits(self):
        self.assertEqual(five(0), 0)
        self.assertEqual(five(31), 255)
        self.assertEqual(five(1), 8)       # 00001 -> 00001000
        self.assertEqual(five(16), 132)    # 10000 -> 10000010

    def test_back_reference_short_and_mid_counts(self):
        # 0x8000 prefix copies 3 pixels (not 2); 0xA000 copies 4 (not 3).
        stream = word(0x1234) + word(0x1234) + word(0x8000 | 1)      # 3 more
        stream += word(0x2222) + word(0x2222) + word(0xA000 | 2)     # 4 more
        # total produced: 2 + 3 + 2 + 4 = 11; fill the rest with literals
        for k in range(64 - 11):
            stream += word(0x0001)
        out = parse(pack([bytes((0, 0)) + stream]))
        self.assertEqual(out["frames"][0]["state"], "decoded")

    def test_back_reference_overlap_propagates_like_codec(self):
        # A backward copy that overlaps its own output must replicate one
        # source pixel repeatedly, byte-by-byte (not a shifted slice).
        white = 0x7FFF  # RGB555 (31,31,31)
        stream = word(white) + word(0xC000 | 1) + bytes((4,))       # dist 1, 8 px
        for k in range(64 - 8):
            stream += word(0x0000)
        out = parse(pack([bytes((0, 0)) + stream]))
        self.assertEqual(out["frames"][0]["state"], "decoded")
        # The literal fills slot 0; the dist-1 copy fills slots 1..8 with
        # the same value, so nine white pixels result in total.
        self.assertEqual(
            out["frames"][0]["crc32"],
            rgb_crc([white] * 9 + [0] * 55),
        )

    def test_slot_first_use_then_reuse_without_offset_bytes(self):
        # Frame 0: 64 distinct literals. Frame 1 defines slot 0 once with a
        # 24-bit offset, then reuses the same slot with no trailing offset.
        base = [0x0100 + k for k in range(64)]
        f0 = frame0_8x8(base)
        # first segment: define slot 0, offset 0, field 31 -> 34 pixels
        seg1 = word(0xE000 | (0 << 10) | 31) + bytes((0, 0, 0))
        # second segment: reuse slot 0 (no offset bytes), 30 pixels
        seg2 = word(0xE000 | (0 << 10) | 27)
        f1 = bytes((0, 0)) + seg1 + seg2
        out = parse(pack([f0, f1]))
        self.assertEqual([f["state"] for f in out["frames"]], ["decoded", "decoded"])
        # Both segments read from the previous frame at offset 0.
        self.assertEqual(out["frames"][1]["crc32"], rgb_crc(base))

    def test_slot_copy_reads_previous_not_current_frame(self):
        # Fill current frame with literals, then ask for a previous-frame
        # copy of a region whose current contents differ.
        base = [0x0ABC] * 64
        f0 = frame0_8x8(base)
        seg = b"".join(word(0x0001) for _ in range(32))
        # slot 0 offset 0, 32 pixels from previous frame starting at out=32
        seg += word(0xE000 | (0 << 10) | 29) + bytes((0, 0, 0))
        f1 = bytes((0, 0)) + seg
        out = parse(pack([f0, f1]))
        self.assertEqual(out["frames"][1]["state"], "decoded")
        self.assertEqual(
            out["frames"][1]["crc32"],
            rgb_crc([0x0001] * 32 + [0x0ABC] * 32),
        )

    def test_rejected_frame_keeps_previous_reference(self):
        base = [0x0555] * 64
        f0 = frame0_8x8(base)
        # Truncated frame: claims a slot offset but provides no bytes.
        bad = bytes((0, 0)) + word(0xE000 | 31)
        # Following frame copies the whole previous frame at offset 0.
        good = bytes((0, 0)) + word(0xE000 | (0 << 10) | 61) + bytes((0, 0, 0))
        out = parse(pack([f0, bad, good]))
        states = [f["state"] for f in out["frames"]]
        self.assertEqual(states, ["decoded", "error", "decoded"])
        self.assertEqual(out["frames"][2]["crc32"], rgb_crc(base))


if __name__ == "__main__":
    unittest.main()
