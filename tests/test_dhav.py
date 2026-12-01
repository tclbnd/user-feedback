import struct
import unittest
import zlib
from pathlib import Path

from dhavkit.dhav import DhavError, parse

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"

KEY, P, AUDIO, SKIP = 0xFD, 0xFC, 0xF0, 0xF1


def slot(tag, sub, value):
    return bytes([tag, sub, value & 0xFF, (value >> 8) & 0xFF])


def geom8(width, height):
    """Compact byte sized geometry: [0x80, 0x00, width, height]."""
    return bytes([0x80, 0x00, width & 0xFF, height & 0xFF])


def geom16(width, height):
    """16 bit geometry slot (sub != 0): width spans tag/sub, height LE16.

    Mirrors the Dahua fixture slot ``80 07 38 04`` for 1920x1080.
    """
    return bytes([width & 0xFF, (width >> 8) & 0xFF,
                  height & 0xFF, (height >> 8) & 0xFF])


def fps(value):
    # Frame rate is carried in the high byte of the slot's value field.
    return bytes([0x81, 0x00, 0x00, value & 0xFF])


def vcodec(codec_id):
    return slot(0x82, codec_id, 0)


def audio_ext(channels, rate):
    return slot(0x83, channels, rate)


def build_frame(ftype, payload, timestamp, ext=b"", audio_type=0, frame_len=None):
    if frame_len is None:
        frame_len = 24 + len(ext) + len(payload) + 8
    header = bytearray(24)
    header[0:4] = b"DHAV"
    header[4] = ftype
    header[5] = audio_type
    struct.pack_into("<I", header, 12, frame_len)
    struct.pack_into("<I", header, 16, timestamp)
    header[22] = len(ext)
    footer = b"dhav" + struct.pack("<I", frame_len)
    return bytes(header) + ext + payload + footer


class TestDhavFixtures(unittest.TestCase):
    def test_camera_example_schema(self):
        res = parse((EXAMPLES / "camera_av.dav").read_bytes())
        self.assertFalse(res["has_dahua_header"])
        self.assertEqual(res["streams"], ["video", "audio"])
        self.assertEqual((res["width"], res["height"]), (80, 60))
        self.assertEqual(res["frame_rate"], 25)
        self.assertEqual(res["video_codec"], "")
        self.assertEqual(res["audio_codec"], "pcm_s8")
        self.assertEqual(res["audio_channels"], 1)
        self.assertEqual(res["frames"], 3)
        self.assertEqual(res["key_frames"], 1)
        self.assertEqual(res["p_frames"], 2)
        self.assertEqual(res["audio_packets"], 1)
        self.assertEqual(res["dropped_leading_p_frames"], 0)
        self.assertEqual(res["skipped_f1_frames"], 0)
        self.assertEqual(res["resync_bytes"], 0)
        self.assertEqual(res["video_pts_list"],
                         [1704895774000, 1704895774000, 1704895775000])
        self.assertEqual(res["audio_pts_list"], [1704895774000])
        self.assertEqual(res["video_bytes"], 76)
        self.assertEqual(res["audio_bytes"], 28)
        self.assertRegex(res["video_crc32"], r"[0-9a-f]{8}")
        self.assertRegex(res["audio_crc32"], r"[0-9a-f]{8}")

    def test_dahua_hd_example(self):
        res = parse((EXAMPLES / "dahua_hd.dav").read_bytes())
        self.assertTrue(res["has_dahua_header"])
        self.assertEqual((res["width"], res["height"]), (1920, 1080))
        self.assertEqual(res["frame_rate"], 20)
        self.assertEqual(res["video_codec"], "mpeg4")
        self.assertEqual(res["audio_codec"], "pcm_s8")
        self.assertEqual(res["audio_channels"], 2)
        self.assertEqual(res["frames"], 1)
        self.assertEqual(res["key_frames"], 1)
        self.assertEqual(res["p_frames"], 0)
        self.assertEqual(res["audio_packets"], 1)

    def test_dahua_header_skip_equals_raw_stream(self):
        raw = (EXAMPLES / "dahua_hd.dav").read_bytes()[0x400:]
        headed = parse((EXAMPLES / "dahua_hd.dav").read_bytes())
        bare = parse(raw)
        self.assertFalse(bare["has_dahua_header"])
        for key in ("streams", "width", "height", "frames", "audio_packets",
                    "video_crc32", "audio_crc32"):
            self.assertEqual(headed[key], bare[key], key)


class TestFrameClassification(unittest.TestCase):
    def test_drop_leading_p_frames_until_keyframe(self):
        data = (
            build_frame(P, b"p0", 1)
            + build_frame(P, b"p1", 2)
            + build_frame(KEY, b"k0", 3, geom8(320, 240) + fps(15))
            + build_frame(P, b"p2", 4)
        )
        res = parse(data)
        self.assertEqual(res["frames"], 2)
        self.assertEqual(res["key_frames"], 1)
        self.assertEqual(res["p_frames"], 1)
        self.assertEqual(res["dropped_leading_p_frames"], 2)
        self.assertEqual(res["video_bytes"], len(b"k0") + len(b"p2"))
        self.assertEqual(res["video_pts_list"], [3000, 4000])

    def test_skip_f1_auxiliary_frames(self):
        data = (
            build_frame(KEY, b"k", 1)
            + build_frame(SKIP, b"aux", 2)
            + build_frame(SKIP, b"aux2", 3)
            + build_frame(P, b"p", 4)
        )
        res = parse(data)
        self.assertEqual(res["frames"], 2)
        self.assertEqual(res["skipped_f1_frames"], 2)
        self.assertEqual(res["video_bytes"], len(b"k") + len(b"p"))

    def test_audio_packets_emitted_even_before_keyframe(self):
        data = build_frame(AUDIO, b"a0", 1, audio_ext(1, 8000)) + build_frame(KEY, b"k", 2)
        res = parse(data)
        self.assertEqual(res["audio_packets"], 1)
        self.assertEqual(res["frames"], 1)
        self.assertEqual(res["streams"], ["audio", "video"])
        self.assertEqual(res["audio_pts_list"], [1000])


class TestExtensionParsing(unittest.TestCase):
    def test_geometry_and_frame_rate_8bit(self):
        data = build_frame(KEY, b"k", 0, geom8(200, 120) + fps(30))
        res = parse(data)
        self.assertEqual((res["width"], res["height"]), (200, 120))
        self.assertEqual(res["frame_rate"], 30)

    def test_geometry_16bit(self):
        data = build_frame(KEY, b"k", 0, geom16(1920, 1080))
        res = parse(data)
        self.assertEqual((res["width"], res["height"]), (1920, 1080))

    def test_all_video_codecs(self):
        names = ("mpeg4", "mjpeg", "h264", "hevc")
        for idx, name in enumerate(names):
            res = parse(build_frame(KEY, b"k", 0, vcodec(idx)))
            self.assertEqual(res["video_codec"], name)

    def test_audio_codec_table_and_params(self):
        names = ("pcm_s8", "pcm_s16le", "pcm_mulaw", "pcm_alaw",
                 "aac", "mp2", "mp3", "adpcm_ms")
        for idx, name in enumerate(names):
            res = parse(build_frame(AUDIO, b"a", 0, audio_ext(2, 16000), audio_type=idx))
            self.assertEqual(res["audio_codec"], name)
            self.assertEqual(res["audio_channels"], 2)
            self.assertEqual(res["sample_rate"], 16000)

    def test_unknown_extension_tags_ignored(self):
        ext = geom8(100, 50) + slot(0x88, 1, 0x0302) + fps(12)
        res = parse(build_frame(KEY, b"k", 0, ext))
        self.assertEqual((res["width"], res["height"]), (100, 50))
        self.assertEqual(res["frame_rate"], 12)

    def test_malformed_extension_length_rejected(self):
        frame = bytearray(build_frame(KEY, b"k", 0, b""))
        frame[22] = 5  # extension length not a multiple of the 4 byte slots
        with self.assertRaises(DhavError):
            parse(bytes(frame))


class TestResync(unittest.TestCase):
    def test_dirty_bytes_between_frames_are_counted(self):
        junk = b"\x00\x11\x22\x33\x44"
        data = build_frame(KEY, b"k", 1) + junk + build_frame(P, b"p", 2)
        res = parse(data)
        self.assertEqual(res["resync_bytes"], len(junk))
        self.assertEqual(res["frames"], 2)

    def test_leading_garbage_before_first_sync(self):
        data = b"XXXX" + build_frame(KEY, b"k", 1)
        res = parse(data)
        self.assertEqual(res["resync_bytes"], 4)
        self.assertEqual(res["key_frames"], 1)

    def test_trailing_junk_without_sync_is_ignored(self):
        data = build_frame(KEY, b"k", 1) + b"\xAA\xBB\xCC"
        res = parse(data)
        self.assertEqual(res["resync_bytes"], 0)
        self.assertEqual(res["frames"], 1)


class TestValidation(unittest.TestCase):
    def test_reject_short_input(self):
        with self.assertRaises(DhavError):
            parse(b"DHAV\xfd")

    def test_reject_non_bytes(self):
        with self.assertRaises(DhavError):
            parse("DHAV")

    def test_missing_frame_sync(self):
        with self.assertRaises(DhavError):
            parse(b"NOPE" + b"\x00" * 32)

    def test_dahua_header_without_sync_rejected(self):
        with self.assertRaises(DhavError):
            parse(b"DAHUA" + b"\x00" * 0x400)

    def test_truncated_frame_body_rejected(self):
        full = build_frame(KEY, b"k" * 16, 1)
        with self.assertRaises(DhavError):
            parse(full[:-4])

    def test_frame_length_smaller_than_minimum_rejected(self):
        frame = bytearray(build_frame(KEY, b"k", 1))
        struct.pack_into("<I", frame, 12, 24)
        with self.assertRaises(DhavError):
            parse(bytes(frame))

    def test_bad_footer_marker_rejected(self):
        frame = bytearray(build_frame(KEY, b"k", 1))
        flen = struct.unpack_from("<I", frame, 12)[0]
        frame[flen - 8:flen - 4] = b"XXXX"
        with self.assertRaises(DhavError):
            parse(bytes(frame))

    def test_footer_length_mismatch_rejected(self):
        frame = bytearray(build_frame(KEY, b"k", 1))
        flen = struct.unpack_from("<I", frame, 12)[0]
        struct.pack_into("<I", frame, flen - 4, flen + 1)
        with self.assertRaises(DhavError):
            parse(bytes(frame))

    def test_truncated_header_at_sync_rejected(self):
        data = build_frame(KEY, b"k", 1) + b"DHAV\xfd"
        with self.assertRaises(DhavError):
            parse(data)

    def test_no_valid_frames_rejected(self):
        with self.assertRaises(DhavError):
            parse(b"DHAV" + b"\x00" * 20)

    def test_unknown_audio_codec_rejected(self):
        frame = build_frame(AUDIO, b"a", 0, audio_ext(1, 8000), audio_type=99)
        with self.assertRaises(DhavError):
            parse(frame)


class TestPayloadAccounting(unittest.TestCase):
    def test_byte_counts_and_crc32(self):
        v1, v2, a1 = b"video-key", b"video-p", b"audio-pcm"
        data = (
            build_frame(KEY, v1, 1)
            + build_frame(P, v2, 2)
            + build_frame(AUDIO, a1, 3, audio_ext(1, 8000))
        )
        res = parse(data)
        joined_video = v1 + v2
        self.assertEqual(res["video_bytes"], len(joined_video))
        self.assertEqual(res["audio_bytes"], len(a1))
        self.assertEqual(res["video_crc32"], f"{zlib.crc32(joined_video) & 0xFFFFFFFF:08x}")
        self.assertEqual(res["audio_crc32"], f"{zlib.crc32(a1) & 0xFFFFFFFF:08x}")

    def test_dropped_leading_p_frames_excluded_from_crc(self):
        orphan, key = b"orphan", b"keyframe"
        data = build_frame(P, orphan, 1) + build_frame(KEY, key, 2)
        res = parse(data)
        self.assertEqual(res["video_bytes"], len(key))
        self.assertEqual(res["video_crc32"], f"{zlib.crc32(key) & 0xFFFFFFFF:08x}")


class TestBytearrayInput(unittest.TestCase):
    def test_accepts_bytearray(self):
        res = parse(bytearray(build_frame(KEY, b"k", 1)))
        self.assertEqual(res["key_frames"], 1)


if __name__ == "__main__":
    unittest.main()
