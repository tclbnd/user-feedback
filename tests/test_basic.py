import struct
import unittest
import zlib

from mwsckit.mwsc import Mwsc, MwscError, parse


def reference_decode(w, h, stream, prev=None):
    """Independent per-pixel reference of the MWSC run format."""
    total = w * h
    buf = bytearray(total * 3)
    prev = bytearray(total * 3) if prev is None else bytearray(prev)
    pos = 0  # pixel index 0 = bottom-left; records fill bottom-up
    i, n = 0, len(stream)
    intra = True

    def take(k):
        nonlocal i
        if i + k > n:
            raise ValueError("truncated record")
        out = stream[i:i + k]
        i += k
        return out

    while i < n:
        b, g, r, tag = take(4)
        if tag == 0xFF:  # copy run, count is u24 LE in the pixel bytes
            count = b | (g << 8) | (r << 16)
            for _ in range(count):
                if pos >= total:
                    raise ValueError("overrun")
                buf[pos * 3:pos * 3 + 3] = prev[pos * 3:pos * 3 + 3]
                pos += 1
            intra = False
        else:
            if tag == 0:  # long fill, u32 LE count follows
                count = struct.unpack("<I", take(4))[0]
            else:
                count = tag
            for _ in range(count):
                if pos >= total:
                    raise ValueError("overrun")
                buf[pos * 3:pos * 3 + 3] = bytes((b, g, r))
                pos += 1
    if pos != total:
        raise ValueError("underfill")
    return bytes(buf), intra


def reference_rgb(w, h, buf):
    """Storage BGR buffer, bottom row first -> RGB bytes top row first."""
    img = bytearray()
    for row in range(h - 1, -1, -1):
        for x in range(w):
            b, g, r = buf[(row * w + x) * 3:(row * w + x) * 3 + 3]
            img += bytes((r, g, b))
    return bytes(img)


def pack(w, h, streams):
    out = b"MWSCPACK" + struct.pack("<HHH", w, h, len(streams))
    for stream in streams:
        pkt = zlib.compress(stream)
        out += struct.pack("<I", len(pkt)) + pkt
    return out


class BasicTests(unittest.TestCase):
    def test_example_header(self):
        with open("examples/lesson.mwsc", "rb") as fh:
            out = parse(fh.read())
        self.assertEqual((out["width"], out["height"], len(out["frames"])), (64, 40, 3))

    def test_bad_magic(self):
        with self.assertRaises(MwscError):
            parse(bytes(16))


class ExampleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open("examples/lesson.mwsc", "rb") as fh:
            cls.data = fh.read()
        cls.w, cls.h, cls.count = struct.unpack_from("<HHH", cls.data, 8)
        pos = 14
        cls.streams = []
        for _ in range(cls.count):
            n, = struct.unpack_from("<I", cls.data, pos)
            cls.streams.append(zlib.decompress(cls.data[pos + 4:pos + 4 + n]))
            pos += 4 + n

    def test_buffers_match_reference(self):
        ref_prev = None
        codec = Mwsc(self.w, self.h)
        for idx, stream in enumerate(self.streams):
            ref_buf, ref_intra = reference_decode(self.w, self.h, stream, ref_prev)
            mod_buf, mod_intra = codec.frame(zlib.compress(stream))
            self.assertEqual(bytes(mod_buf), ref_buf)
            self.assertEqual(mod_intra, ref_intra)
            ref_prev = ref_buf

    def test_key_flags_and_crcs(self):
        out = parse(self.data)
        ref_prev = None
        expected_keys = []
        for stream in self.streams:
            ref_buf, intra = reference_decode(self.w, self.h, stream, ref_prev)
            expected_keys.append(intra)
            ref_prev = ref_buf
        frames = out["frames"]
        self.assertEqual([f["state"] for f in frames], ["decoded"] * 3)
        self.assertEqual([f["key"] for f in frames], expected_keys)
        self.assertEqual(frames[0]["key"], True)
        self.assertEqual(frames[1]["key"], False)
        self.assertEqual(frames[2]["key"], False)
        ref_prev = None
        for frame, stream in zip(frames, self.streams):
            ref_buf, _ = reference_decode(self.w, self.h, stream, ref_prev)
            want = "%08x" % zlib.crc32(reference_rgb(self.w, self.h, ref_buf))
            self.assertEqual(frame["crc32"], want)
            ref_prev = ref_buf

    def test_vertical_flip_and_channel_swap(self):
        buf, _ = reference_decode(self.w, self.h, self.streams[0])
        rgb = reference_rgb(self.w, self.h, buf)
        # Records fill bottom-up: the last storage row (R byte 0x14) is the
        # output top row; BGR (0x8c, 0x3c, 0x14) -> RGB (0x14, 0x3c, 0x8c).
        self.assertEqual(rgb[:3], bytes((0x14, 0x3c, 0x8c)))
        # The first storage row (R byte 0x3b) ends up at the output bottom.
        self.assertEqual(rgb[-3:], bytes((0x3b, 0x82, 0x8c)))
        # Green ramps by 0x0a from one 8-pixel run to the next within a row.
        first_row = rgb[:self.w * 3]
        self.assertEqual([first_row[1 + 3 * x] for x in range(0, self.w, 8)],
                         list(range(0x3c, 0x3c + 10 * (self.w // 8), 10)))

    def test_copy_regions_equal_previous_frame(self):
        f0, _ = reference_decode(self.w, self.h, self.streams[0])
        f1, _ = reference_decode(self.w, self.h, self.streams[1], f0)
        f2, _ = reference_decode(self.w, self.h, self.streams[2], f1)
        # Frame 1: copy 640, fill 1280 grey, copy 640.
        self.assertEqual(f1[:640 * 3], f0[:640 * 3])
        self.assertEqual(f1[1920 * 3:], f0[1920 * 3:])
        self.assertEqual(f1[640 * 3:1920 * 3], b"\xf0\xf0\xf0" * 1280)
        # Frame 2: copy 980, 8 black pixels, copy 1572.
        self.assertEqual(f2[:980 * 3], f1[:980 * 3])
        self.assertEqual(f2[980 * 3:988 * 3], b"\x00" * 24)
        self.assertEqual(f2[988 * 3:], f1[988 * 3:])


class RunEncodingTests(unittest.TestCase):
    def test_extended_fill_is_not_clipped_to_256(self):
        w, h = 32, 16  # 512 pixels
        stream = (bytes((0x10, 0x20, 0x30, 0x00)) + struct.pack("<I", 300)
                  + bytes((0x40, 0x50, 0x60, 0x00)) + struct.pack("<I", 212))
        codec = Mwsc(w, h)
        buf, intra = codec.frame(zlib.compress(stream))
        self.assertEqual(intra, True)
        self.assertEqual(bytes(buf[:300 * 3]), b"\x10\x20\x30" * 300)
        self.assertEqual(bytes(buf[300 * 3:]), b"\x40\x50\x60" * 212)
        self.assertEqual(bytes(buf), reference_decode(w, h, stream)[0])

    def test_normal_and_copy_runs(self):
        w, h = 32, 16  # 512 pixels
        first = bytes((7, 8, 9, 0x00)) + struct.pack("<I", 512)
        # 10 fill + 200 copy + 254 fill + 48 copy = 512
        second = (bytes((0xaa, 0xbb, 0xcc, 10))
                  + struct.pack("<I", 200)[:3] + b"\xff"
                  + bytes((0x01, 0x02, 0x03, 254))
                  + struct.pack("<I", 48)[:3] + b"\xff")
        codec = Mwsc(w, h)
        codec.frame(zlib.compress(first))
        buf, intra = codec.frame(zlib.compress(second))
        self.assertFalse(intra)
        self.assertEqual(bytes(buf), reference_decode(w, h, second,
                                                       reference_decode(w, h, first)[0])[0])

    def test_copy_count_uses_all_three_bytes(self):
        big = 0x123456  # 1193046, uses all three u24 count bytes
        w, h = 1200, 1000  # 1200000 pixels
        first = bytes((7, 8, 9, 0x00)) + struct.pack("<I", w * h)
        second = (struct.pack("<I", big)[:3] + b"\xff"
                  + bytes((1, 2, 3, 0x00)) + struct.pack("<I", w * h - big))
        codec = Mwsc(w, h)
        codec.frame(zlib.compress(first))
        buf, _ = codec.frame(zlib.compress(second))
        self.assertEqual(bytes(buf[:big * 3]), b"\x07\x08\x09" * big)
        self.assertEqual(bytes(buf[big * 3:]), b"\x01\x02\x03" * (w * h - big))

    def test_rgb_output_of_small_picture(self):
        # 2x2: bottom row BGR(10,20,30) x2, then top row BGR(40,50,60) x2.
        stream = bytes((10, 20, 30, 2)) + bytes((40, 50, 60, 2))
        out = parse(pack(2, 2, [stream]))
        frame = out["frames"][0]
        want_img = (bytes((60, 50, 40)) * 2      # output top row, RGB swapped
                    + bytes((30, 20, 10)) * 2)   # output bottom row
        self.assertEqual(frame["crc32"], "%08x" % zlib.crc32(want_img))


class ErrorTests(unittest.TestCase):
    def _expect_error(self, stream):
        with self.assertRaises(MwscError):
            Mwsc(4, 4).frame(zlib.compress(stream))

    def test_truncated_record(self):
        self._expect_error(b"\x00\x00\x00")

    def test_truncated_extended_word(self):
        self._expect_error(bytes((1, 2, 3, 0)) + b"\x01\x02")

    def test_fill_overrun(self):
        self._expect_error(bytes((1, 2, 3, 20)))

    def test_copy_overrun(self):
        self._expect_error(struct.pack("<I", 20)[:3] + b"\xff")

    def test_underfill(self):
        self._expect_error(bytes((1, 2, 3, 8)))

    def test_bad_zlib(self):
        with self.assertRaises(MwscError):
            Mwsc(4, 4).frame(b"not a zlib stream")

    def test_prev_frame_preserved_after_error(self):
        codec = Mwsc(4, 4)
        good = bytes((1, 2, 3, 0)) + struct.pack("<I", 16)
        before, _ = codec.frame(zlib.compress(good))
        with self.assertRaises(MwscError):
            codec.frame(zlib.compress(b"\x00\x00"))
        self.assertEqual(bytes(codec.prev), bytes(before))

    def test_pack_error_is_isolated(self):
        good = bytes((5, 6, 7, 0)) + struct.pack("<I", 16)
        full_copy = struct.pack("<I", 16)[:3] + b"\xff"
        out = parse(pack(4, 4, [good, b"\x01\x02", full_copy]))
        states = [f["state"] for f in out["frames"]]
        self.assertEqual(states, ["decoded", "error", "decoded"])
        # The third frame copies the first frame's picture in full.
        self.assertEqual(out["frames"][2]["crc32"], out["frames"][0]["crc32"])


if __name__ == "__main__":
    unittest.main()
