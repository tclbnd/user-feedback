import struct
import unittest
import zlib
from pathlib import Path

from nuvkit.nuv import NuvError, parse

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def build_header(magic, version=b"0.05\x00", width=320, height=240,
                 pimode=b"I", aspect=1.5, fps=25.0):
    hdr = bytearray(72)
    hdr[0:12] = magic
    hdr[12:12 + len(version)] = version
    struct.pack_into("<4I", hdr, 20, width, height, width, height)
    hdr[36:37] = pimode
    struct.pack_into("<2d", hdr, 40, aspect, fps)
    return bytes(hdr)


def build_frame(rtype, payload=b"", timecode=0, counter=0, flags=0):
    return (rtype + bytes([counter, 0])
            + struct.pack("<i", timecode)
            + len(payload).to_bytes(3, "little")
            + bytes([flags])
            + payload)


class TestNuv(unittest.TestCase):
    def test_examples_basic(self):
        for path in sorted(EXAMPLES.glob("*.nuv")):
            res = parse(path.read_bytes())
            self.assertIn(res["format"], ("nuppel", "mythtv"))
            self.assertIn("video_crc32", res)

    def test_reject_bad_magic(self):
        with self.assertRaises(NuvError):
            parse(b"INVALID_HEADER" * 8)

    def test_nuppel_example_demux(self):
        res = parse((EXAMPLES / "nuppel_rtjpeg.nuv").read_bytes())
        self.assertEqual(res["format"], "nuppel")
        self.assertEqual((res["width"], res["height"]), (384, 288))
        self.assertEqual(res["pimode"], "I")
        self.assertAlmostEqual(res["fps"], 25.0)
        self.assertEqual(res["video_fourcc"], "RJPG")
        self.assertEqual(res["audio_fourcc"], "RAWA")
        self.assertEqual((res["sample_rate"], res["bits_per_sample"], res["channels"]),
                         (44100, 16, 2))
        self.assertEqual(res["frames"], 3)
        self.assertEqual(res["video_keyframes"], 2)
        self.assertEqual(res["audio_frames"], 2)
        self.assertEqual(res["seek_frames"], 0)
        self.assertEqual(res["video_timecodes"], [0, 40, 80])
        self.assertEqual(res["extradata_bytes"], 64 + 16)

    def test_mythtv_example_demux(self):
        res = parse((EXAMPLES / "mythtv_ext.nuv").read_bytes())
        self.assertEqual(res["format"], "mythtv")
        self.assertEqual((res["width"], res["height"]), (720, 480))
        self.assertEqual(res["pimode"], "P")
        self.assertAlmostEqual(res["fps"], 29.97)
        self.assertEqual(res["video_fourcc"], "DIVX")
        self.assertEqual(res["audio_fourcc"], "LAME")
        self.assertEqual((res["sample_rate"], res["bits_per_sample"], res["channels"]),
                         (48000, 16, 2))
        self.assertEqual(res["frames"], 3)
        self.assertEqual(res["video_keyframes"], 3)
        self.assertEqual(res["audio_frames"], 1)
        self.assertEqual(res["seek_frames"], 2)
        self.assertEqual(res["video_timecodes"], [0, 33, 67])

    def test_crc32_covers_payloads_only(self):
        video = b"\x10\x20\x30\x40"
        audio = b"\xaa\xbb\xcc"
        data = (build_header(b"NuppelVideo\x00")
                + build_frame(b"V1", video, timecode=0)
                + build_frame(b"A0", audio, timecode=0))
        res = parse(data)
        self.assertEqual(res["video_crc32"], f"{zlib.crc32(video) & 0xFFFFFFFF:08x}")
        self.assertEqual(res["audio_crc32"], f"{zlib.crc32(audio) & 0xFFFFFFFF:08x}")

    def test_extradata_collected(self):
        payload = b"\x01\x02\x03\x04\x05"
        data = (build_header(b"NuppelVideo\x00")
                + build_frame(b"DR", payload, timecode=0)
                + build_frame(b"DL", payload[:2], timecode=0))
        res = parse(data)
        self.assertEqual(res["extradata_bytes"], len(payload) + 2)
        self.assertEqual(res["extradata_crc32"],
                         f"{zlib.crc32(payload + payload[:2]) & 0xFFFFFFFF:08x}")

    def test_no_streams_reports_absent_audio(self):
        res = parse(build_header(b"NuppelVideo\x00", width=0, height=0))
        self.assertEqual(res["video_fourcc"], "")
        self.assertEqual(res["audio_fourcc"], "")
        self.assertEqual((res["sample_rate"], res["bits_per_sample"], res["channels"]),
                         (0, 0, 0))
        self.assertEqual(res["frames"], 0)
        self.assertEqual(res["video_timecodes"], [])

    def test_missing_stream_video_fourcc_empty(self):
        # Declared audio but no video stream at all.
        ext = struct.pack("<I", 1) + b"\x00" * 4 + b"LAME" + struct.pack("<3i", 48000, 16, 2)
        data = build_header(b"MythTVVideo\x00", version=b"0.07\x00", width=0, height=0,
                            pimode=b"P") + build_frame(b"X0", ext)
        res = parse(data)
        self.assertEqual(res["video_fourcc"], "")
        self.assertEqual(res["audio_fourcc"], "LAME")
        self.assertEqual(res["sample_rate"], 48000)

    def test_truncated_frame_payload(self):
        good = build_header(b"NuppelVideo\x00") + build_frame(b"V1", b"\x00" * 32)
        with self.assertRaises(NuvError):
            parse(good[:-5])

    def test_truncated_frame_header(self):
        data = build_header(b"NuppelVideo\x00") + b"V1\x00\x00\x00\x00\x00\x00\x00"
        with self.assertRaises(NuvError):
            parse(data)

    def test_short_header_rejected(self):
        with self.assertRaises(NuvError):
            parse(b"NuppelVideo\x00" + b"\x00" * 10)

    def test_negative_fps_rejected(self):
        with self.assertRaises(NuvError):
            parse(build_header(b"NuppelVideo\x00", fps=-25.0))

    def test_invalid_pimode_rejected(self):
        with self.assertRaises(NuvError):
            parse(build_header(b"NuppelVideo\x00", pimode=b"Z"))

    def test_audio_zero_rate_rejected(self):
        ext = struct.pack("<I", 1) + b"DIVX" + b"LAME" + struct.pack("<3i", 0, 16, 2)
        data = build_header(b"MythTVVideo\x00", version=b"0.07\x00") + build_frame(b"X0", ext)
        with self.assertRaises(NuvError):
            parse(data)

    def test_audio_negative_channels_rejected(self):
        ext = struct.pack("<I", 1) + b"DIVX" + b"LAME" + struct.pack("<3i", 48000, 16, -1)
        data = build_header(b"MythTVVideo\x00", version=b"0.07\x00") + build_frame(b"X0", ext)
        with self.assertRaises(NuvError):
            parse(data)

    def test_short_extended_header_rejected(self):
        data = build_header(b"MythTVVideo\x00", version=b"0.07\x00") + build_frame(b"X0", b"\x00" * 8)
        with self.assertRaises(NuvError):
            parse(data)

    def test_trailing_zero_padding_tolerated(self):
        data = build_header(b"NuppelVideo\x00") + build_frame(b"V1", b"\x00" * 4) + b"\x00" * 6
        res = parse(data)
        self.assertEqual(res["frames"], 1)


if __name__ == "__main__":
    unittest.main()
