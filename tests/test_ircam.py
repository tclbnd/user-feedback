import pathlib
import struct
import unittest
import zlib

from ircamkit.ircam import parse, IrcamError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"

MAGIC_LE = 0x0001A364
MAGIC_BE = 0x0002A364


def make_tag(code, data, bo="<"):
    """Build one info block, NUL-padded to a 4-byte boundary."""
    size = 4 + len(data)
    pad = -size % 4
    size += pad
    return struct.pack(bo + "HH", size, code) + data + b"\x00" * pad


def make_file(magic=MAGIC_LE, sr=8000.0, channels=1, fmt=2, tags=b"", payload=b""):
    bo = ">" if magic == MAGIC_BE else "<"
    hdr = struct.pack("<I", magic)
    hdr += struct.pack(bo + "fII", sr, channels, fmt)
    hdr += tags
    return hdr.ljust(1024, b"\x00") + payload


class ExampleFileTests(unittest.TestCase):
    def test_vax_s16le(self):
        r = parse((EX / "vax_s16le.sf").read_bytes())
        self.assertEqual(r["endian"], "le")
        self.assertEqual(r["sample_rate"], 16000)
        self.assertEqual(r["channels"], 2)
        self.assertEqual(r["codec"], "pcm_s16le")
        self.assertEqual(r["block_align"], 4)
        self.assertEqual(r["frames"], 4)
        self.assertEqual(r["duration"], 0.00025)
        self.assertEqual(r["comment"], "IRCAM archive take 1")
        self.assertEqual(r["max_pos"], [12, 24])
        self.assertEqual(r["peak"], 32768)
        self.assertEqual(len(r["streams"]), 1)
        st = r["streams"][0]
        self.assertEqual(st["kind"], "audio")
        self.assertEqual(st["codec"], "pcm_s16le")
        self.assertEqual(st["bytes"], 16)
        # s16le payload decodes to itself, so both CRCs match the raw payload.
        raw = (EX / "vax_s16le.sf").read_bytes()[1024:]
        self.assertEqual(st["raw_crc32"], f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}")
        self.assertEqual(st["pcm16_crc32"], st["raw_crc32"])

    def test_sun_be_alaw(self):
        r = parse((EX / "sun_be_alaw.sf").read_bytes())
        self.assertEqual(r["endian"], "be")
        self.assertEqual(r["sample_rate"], 8000)
        self.assertEqual(r["channels"], 1)
        self.assertEqual(r["codec"], "pcm_alaw")
        self.assertEqual(r["block_align"], 1)
        self.assertEqual(r["frames"], 12)
        self.assertEqual(r["duration"], 0.0015)
        self.assertEqual(r["comment"], "Sun BE A-law voice")
        self.assertEqual(r["max_pos"], [])
        self.assertEqual(r["peak"], 32256)


class FormatDecodeTests(unittest.TestCase):
    def test_pcm_s8(self):
        r = parse(make_file(fmt=1, payload=bytes([0x80, 0x00, 0x7F])))
        self.assertEqual(r["codec"], "pcm_s8")
        self.assertEqual(r["block_align"], 1)
        self.assertEqual(r["frames"], 3)
        self.assertEqual(r["peak"], 32768)  # -128 << 8

    def test_pcm_s16le(self):
        r = parse(make_file(fmt=2, payload=struct.pack("<3h", -32768, 0, 32767)))
        self.assertEqual(r["codec"], "pcm_s16le")
        self.assertEqual(r["peak"], 32768)

    def test_pcm_s16be(self):
        r = parse(make_file(magic=MAGIC_BE, fmt=2,
                            payload=struct.pack(">3h", -32768, 0, 32767)))
        self.assertEqual(r["codec"], "pcm_s16be")
        self.assertEqual(r["endian"], "be")
        self.assertEqual(r["peak"], 32768)

    def test_pcm_s24le(self):
        payload = (0x7FFF00).to_bytes(3, "little", signed=True)
        payload += (-0x800000).to_bytes(3, "little", signed=True)
        r = parse(make_file(fmt=6, payload=payload))
        self.assertEqual(r["codec"], "pcm_s24le")
        self.assertEqual(r["block_align"], 3)
        self.assertEqual(r["peak"], 32768)  # 0x7FFF00 >> 8 == 32767, min -> -32768

    def test_pcm_s24be(self):
        payload = (0x7FFF00).to_bytes(3, "big", signed=True)
        payload += (-0x800000).to_bytes(3, "big", signed=True)
        r = parse(make_file(magic=MAGIC_BE, fmt=6, payload=payload))
        self.assertEqual(r["codec"], "pcm_s24be")
        self.assertEqual(r["peak"], 32768)

    def test_pcm_s32le(self):
        r = parse(make_file(fmt=4, payload=struct.pack("<2i", 0x7FFF0000, -0x80000000)))
        self.assertEqual(r["codec"], "pcm_s32le")
        self.assertEqual(r["peak"], 32768)  # >> 16

    def test_pcm_s32be(self):
        r = parse(make_file(magic=MAGIC_BE, fmt=4,
                            payload=struct.pack(">2i", 0x7FFF0000, -0x80000000)))
        self.assertEqual(r["codec"], "pcm_s32be")
        self.assertEqual(r["peak"], 32768)

    def test_pcm_f32le(self):
        r = parse(make_file(fmt=3, payload=struct.pack("<4f", 1.0, -1.0, 0.5, 2.0)))
        self.assertEqual(r["codec"], "pcm_f32le")
        self.assertEqual(r["peak"], 32767)  # 2.0 clamps to 32767

    def test_pcm_f64be(self):
        r = parse(make_file(magic=MAGIC_BE, fmt=5,
                            payload=struct.pack(">3d", 1.0, -1.0, -3.0)))
        self.assertEqual(r["codec"], "pcm_f64be")
        self.assertEqual(r["block_align"], 8)
        self.assertEqual(r["peak"], 32768)  # -3.0 clamps to -32768

    def test_pcm_alaw(self):
        # ITU-T G.711 A-law vectors: 0xD5 -> +8, 0x55 -> -8, 0xAA -> +32256.
        r = parse(make_file(fmt=0x10001, payload=bytes([0xD5, 0x55, 0xAA])))
        self.assertEqual(r["codec"], "pcm_alaw")
        self.assertEqual(r["peak"], 32256)

    def test_pcm_mulaw(self):
        # ITU-T G.711 u-law vectors: 0xFF -> 0, 0x00 -> -32124, 0x7F -> 0.
        r = parse(make_file(fmt=0x10002, payload=bytes([0xFF, 0x00, 0x7F])))
        self.assertEqual(r["codec"], "pcm_mulaw")
        self.assertEqual(r["peak"], 32124)

    def test_alaw_exact_values(self):
        payload = bytes([0xD5, 0x55, 0xAA, 0x2A])
        r = parse(make_file(fmt=0x10001, payload=payload))
        expect = struct.pack("<4h", 8, -8, 32256, -32256)
        self.assertEqual(
            r["streams"][0]["pcm16_crc32"],
            f"{zlib.crc32(expect) & 0xFFFFFFFF:08x}",
        )


class TagTests(unittest.TestCase):
    def test_comment_and_maxamp(self):
        tags = make_tag(2, b"hello \xe4\xb8\x96\xe7\x95\x8c")  # UTF-8 comment
        tags += make_tag(1, struct.pack("<2f2i", 0.5, 0.25, 7, 9))
        tags += make_tag(0, b"")
        r = parse(make_file(channels=2, fmt=2, tags=tags,
                            payload=struct.pack("<4h", 1, 2, 3, 4)))
        self.assertEqual(r["comment"], "hello 世界")
        self.assertEqual(r["max_pos"], [7, 9])

    def test_unknown_tag_skipped(self):
        tags = make_tag(99, b"abcd")
        tags += make_tag(2, b"after")
        r = parse(make_file(tags=tags, payload=struct.pack("<h", 1)))
        self.assertEqual(r["comment"], "after")

    def test_no_tags(self):
        r = parse(make_file(payload=struct.pack("<h", 1)))
        self.assertEqual(r["comment"], "")
        self.assertEqual(r["max_pos"], [])

    def test_tag_size_misaligned(self):
        tags = struct.pack("<HH", 6, 2) + b"ab"  # size not multiple of 4
        with self.assertRaises(IrcamError):
            parse(make_file(tags=tags))

    def test_tag_size_too_small(self):
        tags = struct.pack("<HH", 2, 2)
        with self.assertRaises(IrcamError):
            parse(make_file(tags=tags))

    def test_tag_overruns_header(self):
        tags = struct.pack("<HH", 2000, 2)
        with self.assertRaises(IrcamError):
            parse(make_file(tags=tags))

    def test_maxamp_too_small(self):
        tags = make_tag(1, struct.pack("<fi", 0.5, 3))  # only one channel
        with self.assertRaises(IrcamError):
            parse(make_file(channels=2, tags=tags))

    def test_comment_not_utf8(self):
        tags = make_tag(2, b"bad \xff\xfe comment")
        with self.assertRaises(IrcamError):
            parse(make_file(tags=tags))

    def test_be_tags(self):
        tags = make_tag(2, b"big endian", bo=">")
        tags += make_tag(1, struct.pack(">1f1i", 0.5, 42), bo=">")
        r = parse(make_file(magic=MAGIC_BE, tags=tags,
                            payload=struct.pack(">h", 1)))
        self.assertEqual(r["comment"], "big endian")
        self.assertEqual(r["max_pos"], [42])


class HeaderValidationTests(unittest.TestCase):
    def test_short_file(self):
        with self.assertRaises(IrcamError):
            parse(b"\x00" * 100)

    def test_non_bytes_input(self):
        with self.assertRaises(IrcamError):
            parse("not bytes")

    def test_bad_magic(self):
        with self.assertRaises(IrcamError):
            parse(b"\x00" * 1024)

    def test_all_seven_magics_accepted(self):
        for n in range(1, 8):
            magic = 0x0001A364 + ((n - 1) << 16)
            r = parse(make_file(magic=magic, payload=struct.pack("<h", 0)
                                if magic != MAGIC_BE else struct.pack(">h", 0)))
            self.assertEqual(r["endian"], "be" if magic == MAGIC_BE else "le")

    def test_zero_channels(self):
        with self.assertRaises(IrcamError):
            parse(make_file(channels=0))

    def test_bad_sample_rate(self):
        for sr in (0.0, -1.0, float("nan"), float("inf")):
            with self.assertRaises(IrcamError):
                parse(make_file(sr=sr))

    def test_unknown_format(self):
        with self.assertRaises(IrcamError):
            parse(make_file(fmt=0xDEAD))

    def test_unaligned_payload(self):
        with self.assertRaises(IrcamError):
            parse(make_file(channels=2, fmt=2, payload=b"\x00" * 5))

    def test_empty_payload_ok(self):
        r = parse(make_file())
        self.assertEqual(r["frames"], 0)
        self.assertEqual(r["peak"], 0)
        self.assertEqual(r["duration"], 0.0)

    def test_non_finite_float_sample(self):
        with self.assertRaises(IrcamError):
            parse(make_file(fmt=3, payload=struct.pack("<f", float("nan"))))


if __name__ == "__main__":
    unittest.main()
