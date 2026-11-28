import unittest

from anmkit.anm import AnmError, parse


def pack(w, h, records, palette=b""):
    pal = bytes(1024)
    if palette:
        pal = palette + bytes(1024 - len(palette))
    return b"DPANMSEQ" + w.to_bytes(2, "little") + h.to_bytes(2, "little") + len(records).to_bytes(2, "little") + bytes(2) \
        + pal + b"".join(len(r).to_bytes(4, "little") + r for r in records)


HDR = bytes([0x42, 0, 0, 0])
STOP = bytes([0x80, 0, 0])


class BasicTests(unittest.TestCase):
    def test_stop_only(self):
        out = parse(pack(4, 4, [HDR + STOP]))
        self.assertEqual(out["frames"][0]["ok"], True)

    def test_bad_magic(self):
        with self.assertRaises(AnmError):
            parse(b"LPF ANIM" + bytes(1100))

    def test_short_copy_and_skip(self):
        from anmkit.anm import decode
        # copy three literals, skip two, copy two: only the copied cells change.
        pic = bytearray(8)
        decode(pic, HDR + bytes([0x03, 11, 12, 13, 0x82, 0x02, 21, 22]) + STOP)
        self.assertEqual(bytes(pic), bytes([11, 12, 13, 0, 0, 21, 22, 0]))

    def test_short_solid_run_colour_before_length(self):
        from anmkit.anm import decode
        pic = bytearray(6)
        # 00 <colour=7> <length=4>: colour first, length second.
        decode(pic, HDR + bytes([0x00, 0x07, 0x04]) + STOP)
        self.assertEqual(bytes(pic), bytes([7, 7, 7, 7, 0, 0]))

    def test_extended_skip_copy_fill(self):
        from anmkit.anm import decode
        pic = bytearray(12)
        rec = HDR
        rec += bytes([0x80]) + (0x4000 | 4).to_bytes(2, "little")   # kind 1 reserved -> skip 4
        rec += bytes([0x80]) + (0x8000 | 3).to_bytes(2, "little") + bytes([9, 8, 7])  # long copy 3
        rec += bytes([0x80]) + (0xC000 | 5).to_bytes(2, "little") + bytes([1])  # long fill 5, colour 1
        rec += STOP
        decode(pic, rec)
        self.assertEqual(bytes(pic), bytes([0, 0, 0, 0, 9, 8, 7, 1, 1, 1, 1, 1]))

    def test_long_skip_uses_full_14_bit_count(self):
        from anmkit.anm import decode
        # A far jump with the upper count bits set: kind 0, count 0x3001, then one painted pixel.
        pic = bytearray(0x3002)
        rec = HDR + bytes([0x80]) + (0x3001).to_bytes(2, "little")
        rec += bytes([0x00, 0x07, 0x01]) + STOP
        decode(pic, rec)
        self.assertEqual(sum(pic), 7)
        self.assertEqual(pic[-1], 7)
        # All 14 count bits set is still a kind-0 skip that touches nothing.
        pic2 = bytearray(0x3FFF)
        decode(pic2, HDR + bytes([0x80]) + (0x3FFF).to_bytes(2, "little") + STOP)
        self.assertEqual(sum(pic2), 0)

    def test_palette_is_bgr(self):
        # Entry 1 stored as B=30, G=20, R=10 -> shown as RGB (10, 20, 30).
        pal = bytes(4) + bytes([30, 20, 10, 0])
        out = parse(pack(1, 1, [HDR + bytes([0x00, 0x01, 0x01]) + STOP], pal))
        import zlib
        self.assertEqual(out["frames"][0]["crc32"], "%08x" % zlib.crc32(bytes([10, 20, 30])))

    def test_rejected_record_leaves_picture_unchanged(self):
        from anmkit.anm import decode
        pic = bytearray(4)
        pic[:] = bytes([5, 5, 5, 5])
        with self.assertRaises(AnmError):
            # A copy claiming more literal bytes than the record holds is rejected.
            decode(pic, HDR + bytes([0x05, 1, 2]))
        self.assertEqual(bytes(pic), bytes([5, 5, 5, 5]))

    def test_overflow_run_is_rejected(self):
        from anmkit.anm import decode
        pic = bytearray(4)
        with self.assertRaises(AnmError):
            decode(pic, HDR + bytes([0x00, 0x09, 0x05]) + STOP)
        self.assertEqual(bytes(pic), bytes(4))

    def test_ok_false_reported_without_losing_prior_frame(self):
        # First frame paints a solid colour; the second is invalid and must not alter the picture.
        good = HDR + bytes([0x00, 0x02, 0x04]) + STOP
        bad = HDR + bytes([0x03, 9, 9])  # claims three literals, only two present
        out = parse(pack(4, 1, [good, bad]))
        self.assertEqual(out["frames"][0]["ok"], True)
        self.assertEqual(out["frames"][1]["ok"], False)
        self.assertEqual(out["frames"][1]["crc32"], out["frames"][0]["crc32"])


if __name__ == "__main__":
    unittest.main()
