import struct
import unittest
import zlib

from cscdkit.cscd import CscdError, decode_frame, lzo1x_decompress, parse


def pack(w, h, bpp, pkts):
    return (b"CSCDSEQ0" + struct.pack("<HHBH", w, h, bpp, len(pkts))
            + b"".join(struct.pack("<I", len(p)) + p for p in pkts))


def tight(rows):
    """Pack rows without padding, top-down (the decoder's output format)."""
    return b"".join(rows)


def flip_rows(raw, line):
    """Reverse the row order of a bottom-up buffer (the decoder's view)."""
    return b"".join(raw[i:i + line] for i in range(len(raw) - line, -1, -line))


def pad4(row):
    return row + bytes(-len(row) % 4)


def zlib_pkt(raw, key=True, mode=1):
    return bytes([(mode << 1) | int(key), 0]) + zlib.compress(raw)


def lzo_pkt(blob, key=True):
    """LZO1X packets carry the raw compressed block after the two flag bytes."""
    return bytes([(0 << 1) | int(key), 0]) + blob


# LZO1X vectors produced with the reference lzo1x_1_compress.
# 4x3 24bpp frame, 12-byte rows; the encoder stores rows bottom-up.
LZO_KEY_RAW = bytes.fromhex(
    "101112131415161718191a1baaaaaaaabbbbbbbbbbbbbbbb303132333435363738393a3b")
LZO_KEY_BLOB = bytes.fromhex(
    "35101112131415161718191a1baaaaaaaabbbbbbbbbbbbbbbb30"
    "3132333435363738393a3b110000")
LZO_DELTA_RAW = bytes.fromhex(
    "01010101010101010101010102020202020200ffffffffffff"
    "01ff01ff01ff01ff01ff01")
LZO_DELTA_BLOB = bytes.fromhex(
    "020101010101d1000280000f00ffffffffffff01ff01ff01ff01ff01ff01110000")

LZO_KEY_PIC = flip_rows(LZO_KEY_RAW, 12)


class BasicTests(unittest.TestCase):
    def test_solid_zlib_keyframe(self):
        # 4x2 32bpp solid frame (already 4-byte aligned, symmetric vertically)
        raw = bytes([0x22] * (4 * 2 * 4))
        pkt = bytes([0x03, 0x00]) + zlib.compress(raw)
        out = parse(pack(4, 2, 32, [pkt]))
        f0 = out["frames"][0]
        self.assertTrue(f0["ok"] and f0["keyframe"])
        self.assertEqual(f0["mode"], "zlib")
        self.assertEqual(f0["crc32"], "%08x" % zlib.crc32(raw))

    def test_bad_magic(self):
        with self.assertRaises(CscdError):
            parse(b"NOTCSCD!" + bytes(20))

    def test_header_validation(self):
        with self.assertRaises(CscdError):
            parse(pack(0, 4, 32, []))
        with self.assertRaises(CscdError):
            parse(pack(4, 4, 12, []))


class RowLayoutTests(unittest.TestCase):
    def test_padding_and_vertical_flip(self):
        # 3x2 24bpp: tight row is 9 bytes, aligned row is 12 bytes.
        top = bytes(range(0x00, 0x09))
        bottom = bytes(range(0x40, 0x49))
        raw = pad4(bottom) + pad4(top)  # rows stored bottom-up
        pkt = zlib_pkt(raw)
        out = parse(pack(3, 2, 24, [pkt]))
        self.assertEqual(out["frames"][0]["crc32"],
                         "%08x" % zlib.crc32(tight([top, bottom])))
        self.assertEqual(len(raw), 24)

    def test_padding_is_not_pixel_data(self):
        # Padding bytes must be dropped, not merged into the neighbouring row.
        # 3x2 24bpp: 9-byte rows padded to 12 bytes.
        top = bytes(range(9))
        bottom = bytes(range(0x80, 0x89))
        raw = pad4(bottom) + pad4(top)
        self.assertEqual(len(raw), 24)
        pic = bytearray(18)
        decode_frame(zlib_pkt(raw), 3, 2, 24, pic)
        self.assertEqual(bytes(pic), tight([top, bottom]))

    def test_legacy_tight_stride(self):
        # Older encoder wrote rows without padding at all.
        # 3x2 24bpp: 9-byte rows would be padded to 12 normally.
        top = bytes(range(9))
        bottom = bytes(range(0x80, 0x89))
        raw = bottom + top
        pic = bytearray(18)
        decode_frame(zlib_pkt(raw), 3, 2, 24, pic)
        self.assertEqual(bytes(pic), tight([top, bottom]))

    def test_legacy_short_last_row(self):
        # Older encoder kept aligned rows but omitted the final row's padding.
        w, h, bpp = 3, 4, 24
        top_rows = [bytes([i] * 9) for i in range(4)]
        stored = [pad4(r) for r in top_rows]
        raw = b"".join(reversed(stored))[:-3]  # last stored row left tight
        pic = bytearray(w * h * 3)
        decode_frame(zlib_pkt(raw), w, h, bpp, pic)
        self.assertEqual(bytes(pic), tight(top_rows))

    def test_size_mismatch_rejected(self):
        raw = bytes(10)  # not a valid multiple for 3x2 24bpp
        with self.assertRaises(CscdError):
            decode_frame(zlib_pkt(raw), 3, 2, 24, bytearray(18))

    def test_odd_width_examples(self):
        # The shipped example has width 3, so padding and flip both matter.
        with open("examples/capture_zlib.cscd", "rb") as fh:
            out = parse(fh.read())
        self.assertEqual(out["width"], 3)
        self.assertEqual(out["height"], 3)
        self.assertTrue(all(f["ok"] for f in out["frames"]))
        self.assertEqual([f["keyframe"] for f in out["frames"]], [True, False])

        # 3x3 24bpp key frame stored bottom-up with 12-byte rows.
        pic = bytes.fromhex(
            "131415161718191a1b0a0b0c0d0e0f101112010203040506070809")
        self.assertEqual(out["frames"][0]["crc32"], "%08x" % zlib.crc32(pic))
        # The delta adds 0x14 to every pixel byte modulo 256.
        merged = bytes((a + 0x14) & 0xFF for a in pic)
        self.assertEqual(out["frames"][1]["crc32"], "%08x" % zlib.crc32(merged))


class DeltaTests(unittest.TestCase):
    def test_delta_adds_bytewise_mod_256(self):
        w, h, bpp = 2, 1, 16
        base = bytes([250, 10, 0, 255])
        delta = bytes([10, 250, 1, 2])
        base_pkt = zlib_pkt(base, key=True)
        delta_pkt = zlib_pkt(delta, key=False)
        out = parse(pack(w, h, bpp, [base_pkt, delta_pkt]))
        self.assertTrue(all(f["ok"] for f in out["frames"]))
        merged = bytes([(a + b) & 0xFF for a, b in zip(base, delta)])
        self.assertEqual(out["frames"][1]["crc32"], "%08x" % zlib.crc32(merged))
        # XOR would have produced a different picture.
        self.assertNotEqual(out["frames"][1]["crc32"],
                            "%08x" % zlib.crc32(bytes(a ^ b for a, b in zip(base, delta))))

    def test_delta_uses_previous_frame(self):
        pic = bytearray([1, 2, 3, 4])
        decode_frame(zlib_pkt(bytes([1, 2, 3, 4]), key=True), 2, 1, 16, pic)
        decode_frame(zlib_pkt(bytes([255, 255, 255, 255]), key=False), 2, 1, 16, pic)
        self.assertEqual(bytes(pic), bytes([0, 1, 2, 3]))


class LzoTests(unittest.TestCase):
    def test_lzo_keyframe(self):
        pic = bytearray(36)
        info = decode_frame(lzo_pkt(LZO_KEY_BLOB), 4, 3, 24, pic)
        self.assertTrue(info["ok"] and info["keyframe"])
        self.assertEqual(info["mode"], "lzo")
        self.assertEqual(bytes(pic), LZO_KEY_PIC)

    def test_lzo_delta(self):
        pic = bytearray(LZO_KEY_PIC)
        info = decode_frame(lzo_pkt(LZO_DELTA_BLOB, key=False), 4, 3, 24, pic)
        self.assertTrue(info["ok"] and not info["keyframe"])
        delta_pic = flip_rows(LZO_DELTA_RAW, 12)
        expected = bytes((a + b) & 0xFF for a, b in zip(LZO_KEY_PIC, delta_pic))
        self.assertEqual(bytes(pic), expected)
        self.assertEqual(info["crc32"], "%08x" % zlib.crc32(expected))

    def test_lzo_example_file(self):
        with open("examples/capture_lzo.cscd", "rb") as fh:
            out = parse(fh.read())
        self.assertEqual((out["width"], out["height"], out["bpp"]), (4, 4, 16))
        self.assertEqual([f["mode"] for f in out["frames"]], ["lzo", "lzo"])
        self.assertTrue(all(f["ok"] for f in out["frames"]))

    def test_lzo_truncated(self):
        for blob in (b"", b"\x15", LZO_KEY_BLOB[:-3]):
            with self.assertRaises(CscdError):
                lzo1x_decompress(blob)

    def test_lzo_long_literal_run(self):
        # A stream starting with a literal run longer than the inline forms.
        raw = bytes.fromhex(
            "7942bdf22106f0847762f0f3cb4d764dc7072051159a0f89f2c6dacae344bb31"
            "1245fd6f84df9ad7c5b3d076ac0e8f53a7356c88913f20f6f72db022d24d0a96"
            "dad43c1617c1a98e78129e0327371065d095864f15ada0b846c1c0ebc5348adc"
            "799adf849bad05d4a10ac0441eaaeeb4b48efa0b1f0abd80e998a35aba5ea0bd"
            "8799c1350d439e71897aa75fde3134a4aa72e05628ac6fe68a733d1161a15d8e"
            "ae2bb042d7958aedb1d594d6d112d34f6602f4de7110e993ae7422923d7d1711"
            "65dc1906f63d57997a0ad31b3aae4081f41fb471653e3d577a8c4103f9cc198a"
            "7f89d81af2a5001c40173f1923f7102cfaa150a124b3c5c79bb88761a8db3f41"
            "01c2285b15bfebc216dc1bbefea1d7d6eb097d6f8a24d972da420ea6bf863eed"
            "3fc037a33402f24978c7162f")
        blob = bytes.fromhex("00001b") + raw + bytes.fromhex("110000")
        self.assertEqual(lzo1x_decompress(blob), raw)

    def test_lzo_overlapping_match(self):
        # "AB" followed by a long run of "C" encoded as an overlapping match.
        blob = bytes.fromhex("03414243434343209300000d43434343434343434343434343434343110000")
        self.assertEqual(lzo1x_decompress(blob), b"AB" + b"C" * 200)

    def test_lzo_leading_short_literal_run(self):
        # ``t > 17`` starts the stream with 1..3 literals and a match.
        self.assertEqual(lzo1x_decompress(bytes.fromhex("196162616261626162110000")),
                         b"abababab")
        self.assertEqual(lzo1x_decompress(bytes.fromhex("1a616263616263616263110000")),
                         b"abcabcabc")
        self.assertEqual(lzo1x_decompress(bytes.fromhex("1d787978797879787978797879110000")),
                         b"xyxyxyxyxyxy")


class CompressionModeTests(unittest.TestCase):
    def test_unsupported_mode_fails_frame_only(self):
        pkt = bytes([0b00000111, 0]) + b"whatever"  # mode 3
        out = parse(pack(2, 1, 16, [pkt, zlib_pkt(bytes(4))]))
        self.assertFalse(out["frames"][0]["ok"])
        self.assertIsNone(out["frames"][0]["mode"])
        self.assertTrue(out["frames"][1]["ok"])

    def test_too_small_packet(self):
        out = parse(pack(2, 1, 16, [b"\x01"]))
        self.assertFalse(out["frames"][0]["ok"])

    def test_corrupt_zlib_frame_does_not_abort(self):
        bad = bytes([0x03, 0]) + b"not zlib data"
        good = zlib_pkt(bytes([1, 2, 3, 4]))
        out = parse(pack(2, 1, 16, [bad, good]))
        self.assertEqual([f["ok"] for f in out["frames"]], [False, True])

    def test_corrupt_delta_keeps_previous_picture(self):
        base = bytes([10, 20, 30, 40])
        bad = bytes([0x02, 0]) + b"\x00\x00\x00"
        tail = zlib_pkt(bytes([1, 1, 1, 1]), key=False)
        out = parse(pack(2, 1, 16, [zlib_pkt(base), bad, tail]))
        self.assertEqual([f["ok"] for f in out["frames"]], [True, False, True])
        merged = bytes((a + 1) & 0xFF for a in base)
        self.assertEqual(out["frames"][2]["crc32"], "%08x" % zlib.crc32(merged))

    def test_framing_errors_are_fatal(self):
        data = pack(2, 1, 16, [zlib_pkt(bytes(4))])
        with self.assertRaises(CscdError):
            parse(data[:-2])  # payload truncated
        truncated_table = data[:17]
        with self.assertRaises(CscdError):
            parse(truncated_table)


if __name__ == "__main__":
    unittest.main()
