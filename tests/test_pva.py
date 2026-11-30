import pathlib
import struct
import unittest
import zlib

from pvakit.pva import (
    PVA_MAGIC,
    PvaError,
    _parse_pes_pts,
    parse,
)

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


# --------------------------------------------------------------------------- #
# packet builders
# --------------------------------------------------------------------------- #
def pva_packet(sid, counter, payload, flags=0x00):
    """Wrap *payload* in an 8-byte TechnoTrend PVA header."""
    return (PVA_MAGIC + bytes([sid, counter, 0x55, flags]) +
            struct.pack(">H", len(payload)) + payload)


def video_packet(counter, payload, pts=None, flags=0x00):
    if pts is not None:
        flags |= 0x10
        payload = struct.pack(">I", pts) + payload
    return pva_packet(1, counter, payload, flags)


def encode_pts33(value):
    """Encode a 33-bit 90 kHz PTS into the 5-byte MPEG-2 PES stamp layout."""
    value &= 0x1FFFFFFFF
    return bytes([
        0x21 | ((value >> 29) & 0x0E),
        (value >> 22) & 0xFF,
        0x01 | ((value >> 14) & 0xFE),
        (value >> 7) & 0xFF,
        0x01 | ((value & 0x7F) << 1),
    ])


def pes_packet(pts, es, stream_id=0xC0, pes_len=None):
    """Build an MPEG-2 audio PES packet with a PTS-only optional header."""
    stamp = encode_pts33(pts)
    header_data = stamp
    head = b"\x00\x00\x01" + bytes([stream_id])
    if pes_len is None:
        pes_len = 3 + len(header_data) + len(es)  # after the 2-byte length field
    return (head + struct.pack(">H", pes_len) + b"\x80\x80" +
            bytes([len(header_data)]) + header_data + es)


def crc32_hex(data):
    return "%08x" % (zlib.crc32(data) & 0xFFFFFFFF)


# --------------------------------------------------------------------------- #
# tests against the shipped capture files
# --------------------------------------------------------------------------- #
class SampleFileTests(unittest.TestCase):
    def test_video_pts(self):
        r = parse((EX / "video_pts.pva").read_bytes())
        self.assertEqual(r["frames"], 3)
        self.assertEqual([s["kind"] for s in r["streams"]], ["video"])

        pts = [p["pts"] for p in r["packets"]]
        self.assertEqual(pts, [90000, None, 180000])
        # 32-bit 90 kHz PTS prefixes are exposed as pre_bytes, never as ES.
        self.assertEqual([p["pre_bytes"] for p in r["packets"]], [4, 0, 4])
        self.assertTrue(all(p["post_bytes"] == 0 for p in r["packets"]))
        self.assertEqual(r["duration"], 1.0)

        es = b"MPEG2_SEQ_HDR_001MPEG2_SLICE_CONT_02MPEG2_PIC_FRAME_003"
        self.assertEqual(r["streams"][0]["bytes"], len(es))
        self.assertEqual(r["streams"][0]["crc32"], crc32_hex(es))
        # per-packet crc covers the full PVA payload including the PTS prefix
        for pkt in r["packets"]:
            self.assertEqual(len(pkt["crc32"]), 8)

    def test_av_pes_split(self):
        r = parse((EX / "av_pes_split.pva").read_bytes())
        self.assertEqual(r["frames"], 5)
        self.assertEqual([s["kind"] for s in r["streams"]], ["video", "audio"])

        audio = [p for p in r["packets"] if p["stream"] == "audio"]
        video = [p for p in r["packets"] if p["stream"] == "video"]

        # video timestamps and prefix accounting
        self.assertEqual([p["pts"] for p in video], [90000, 180000])
        self.assertTrue(all(p["pre_bytes"] == 4 for p in video))

        # first audio PES is split over two PVA packets, with a video packet
        # interleaved between the two pieces
        start, cont = audio[0], audio[1]
        self.assertTrue(start["pes_start"])
        self.assertFalse(start["continue_pes"])
        self.assertTrue(start["pes_complete"])
        self.assertEqual(start["pes_packets"], 2)
        self.assertEqual(start["pts"], 93600)      # 33-bit PTS decoded
        self.assertTrue(cont["continue_pes"])
        self.assertFalse(cont["pes_start"])
        self.assertEqual(cont["pts"], 93600)       # PTS carried over
        self.assertFalse(cont["corrupted"])

        # second audio PES fits in a single PVA packet
        single = audio[2]
        self.assertTrue(single["pes_start"])
        self.assertTrue(single["pes_complete"])
        self.assertEqual(single["pes_packets"], 1)
        self.assertEqual(single["pts"], 183600)

        # reconstructed elementary streams are byte exact (PES header gone)
        audio_es = b"MP2_FRAME_PART1_MP2_FRAME_PART2_ENDMP2_FRAME_SINGLE"
        video_es = b"VID_KEY_FRAME_AAAAVID_P_FRAME_BBBBBB"
        audio_summary = next(s for s in r["streams"] if s["kind"] == "audio")
        video_summary = next(s for s in r["streams"] if s["kind"] == "video")
        self.assertEqual(audio_summary["bytes"], len(audio_es))
        self.assertEqual(audio_summary["crc32"], crc32_hex(audio_es))
        self.assertEqual(video_summary["crc32"], crc32_hex(video_es))

        # duration spans min->max of all 90 kHz timestamps, both streams
        self.assertEqual(r["duration"], round((183600 - 90000) / 90000, 6))

    def test_bad_stream(self):
        with self.assertRaises(PvaError):
            parse(b"NOT_PVA_STREAM_DATA")


# --------------------------------------------------------------------------- #
# synthetic behaviour tests
# --------------------------------------------------------------------------- #
class VideoTests(unittest.TestCase):
    def test_pts_prefix_and_post_bytes(self):
        es = b"\x00\x00\x01\xB5frame-data" + b"\xFF\xFF\xFF"
        data = video_packet(7, es, pts=0x01020304, flags=0x01)
        r = parse(data)
        pkt = r["packets"][0]
        self.assertEqual(pkt["stream"], "video")
        self.assertEqual(pkt["counter"], 7)
        self.assertEqual(pkt["pts"], 0x01020304)
        self.assertEqual(pkt["pre_bytes"], 4)
        self.assertEqual(pkt["post_bytes"], 3)              # 0xFF stuffing
        # only real ES bytes (no PTS prefix, no stuffing) reach the stream
        self.assertEqual(r["streams"][0]["bytes"], len(es) - 3)

    def test_video_packet_without_pts(self):
        data = video_packet(3, b"raw-es-bytes")
        pkt = parse(data)["packets"][0]
        self.assertIsNone(pkt["pts"])
        self.assertEqual(pkt["pre_bytes"], 0)
        self.assertEqual(pkt["post_bytes"], 0)

    def test_video_pts_wraps_32bit(self):
        data = video_packet(0, b"a", pts=0xFFFFFFFF)
        self.assertEqual(parse(data)["packets"][0]["pts"], 0xFFFFFFFF)


class PesPtsTests(unittest.TestCase):
    def test_pts33_roundtrip_high_bits(self):
        for value in (0, 1, 90000, 0x1FFFFFFFF, 0x123456789):
            self.assertEqual(_parse_pes_pts(encode_pts33(value)), value)

    def test_pts33_marker_bits_validated(self):
        stamp = bytearray(encode_pts33(12345))
        stamp[2] &= 0xFE          # clear a marker bit
        with self.assertRaises(ValueError):
            _parse_pes_pts(bytes(stamp))

    def test_pts33_short_field(self):
        with self.assertRaises(ValueError):
            _parse_pes_pts(b"\x21\x00")


class AudioPesTests(unittest.TestCase):
    def test_single_packet_pes(self):
        payload = pes_packet(45000, b"one-frame")
        r = parse(pva_packet(2, 0, payload))
        pkt = r["packets"][0]
        self.assertEqual(pkt["stream"], "audio")
        self.assertEqual(pkt["pts"], 45000)
        self.assertTrue(pkt["pes_start"])
        self.assertTrue(pkt["pes_complete"])
        self.assertEqual(pkt["pes_packets"], 1)
        self.assertFalse(pkt["corrupted"])
        self.assertEqual(r["streams"][0]["kind"], "audio")
        self.assertEqual(r["streams"][0]["bytes"], len(b"one-frame"))

    def test_continuation_with_interleaved_video(self):
        es1, es2, es3 = b"AAAA", b"BBBB", b"CCCC"
        full_es = es1 + es2 + es3
        # declare an ES length matching the three pieces
        pes_len = 3 + 5 + len(full_es)
        start = pes_packet(90000, es1, pes_len=pes_len)
        data = (
            pva_packet(2, 0, start) +
            video_packet(0, b"interleaved-video", pts=91000) +
            pva_packet(2, 1, es2) +
            pva_packet(2, 2, es3) +
            video_packet(1, b"later-video", pts=92000)
        )
        r = parse(data)
        audio = [p for p in r["packets"] if p["stream"] == "audio"]
        self.assertEqual(len(audio), 3)
        self.assertTrue(audio[0]["pes_start"])
        self.assertTrue(audio[0]["pes_complete"])
        self.assertEqual(audio[0]["pes_packets"], 3)
        self.assertTrue(all(p["pts"] == 90000 for p in audio))
        self.assertTrue(all(p["continue_pes"] == (i > 0)
                            for i, p in enumerate(audio)))
        summary = next(s for s in r["streams"] if s["kind"] == "audio")
        self.assertEqual(summary["bytes"], len(full_es))
        self.assertEqual(summary["crc32"], crc32_hex(full_es))

    def test_new_start_code_closes_open_pes(self):
        # PES_packet_length left untrusted: the second start code must finish
        # the first PES even though its declared length was never reached.
        first = pes_packet(1000, b"part1", pes_len=600)
        data = (
            pva_packet(2, 0, first) +
            pva_packet(2, 1, b"part2") +
            pva_packet(2, 2, pes_packet(2000, b"next"))
        )
        r = parse(data)
        audio = r["packets"]
        self.assertTrue(audio[0]["pes_complete"])
        self.assertEqual(audio[0]["pes_packets"], 2)
        self.assertTrue(audio[2]["pes_start"])
        self.assertEqual(audio[2]["pts"], 2000)

    def test_unterminated_pes_at_eof(self):
        start = pes_packet(5000, b"only-part", pes_len=900)
        r = parse(pva_packet(2, 0, start) + pva_packet(2, 1, b"tail"))
        start_pkt = r["packets"][0]
        self.assertFalse(start_pkt["pes_complete"])   # truncated at EOF
        self.assertEqual(start_pkt["pes_packets"], 2)
        # ES bytes collected so far are still exposed
        self.assertEqual(r["streams"][0]["bytes"], len(b"only-parttail"))


class RecoveryTests(unittest.TestCase):
    def test_leading_and_middle_garbage_resync(self):
        good = video_packet(0, b"frame", pts=90000)
        garbage = b"\xDE\xAD\xBE\xEF\x00"
        middle = b"\x12\x34"
        data = garbage + good + middle + video_packet(1, b"frame2", pts=93000)
        r = parse(data)
        self.assertEqual(r["frames"], 2)
        self.assertEqual(r["resync_bytes"], len(garbage) + len(middle))
        self.assertEqual(r["resync_events"], 2)
        self.assertEqual([p["counter"] for p in r["packets"]], [0, 1])

    def test_garbage_containing_av_text_resyncs(self):
        # "AV" appears inside garbage but does not form a valid header; the
        # parser must skip it and find the real packet afterwards.
        data = b"xxAVzz" + video_packet(0, b"ok")
        r = parse(data)
        self.assertEqual(r["frames"], 1)
        self.assertEqual(r["resync_bytes"], 6)

    def test_corrupted_audio_start_recovers(self):
        bad = b"\x00\x00\x01\xE0" + b"\x00" * 12      # video stream_id 0xE0
        good = pes_packet(777, b"clean-frame")
        data = (
            pva_packet(2, 0, bad) +
            pva_packet(2, 1, good)
        )
        r = parse(data)
        bad_pkt, good_pkt = r["packets"]
        self.assertTrue(bad_pkt["corrupted"])
        self.assertTrue(bad_pkt["pes_start"])
        self.assertIn("stream_id", bad_pkt["error"])
        self.assertFalse(good_pkt["corrupted"])
        self.assertTrue(good_pkt["pes_complete"])
        self.assertEqual(good_pkt["pts"], 777)
        # corrupted packet contributes no elementary bytes
        self.assertEqual(r["streams"][0]["bytes"], len(b"clean-frame"))

    def test_orphan_continuation_is_dropped(self):
        data = pva_packet(2, 5, b"no-pes-header-here")
        r = parse(data)
        pkt = r["packets"][0]
        self.assertTrue(pkt["corrupted"])
        self.assertTrue(pkt["continue_pes"])
        self.assertEqual(r["streams"], [])

    def test_corrupted_start_does_not_poison_next_continuation(self):
        bad = b"garbage-start"
        # declared length exceeds the available ES so es2 is a true continuation
        good_start = pes_packet(888, b"es1", pes_len=100)
        data = (
            pva_packet(2, 0, bad) +
            pva_packet(2, 1, good_start) +
            pva_packet(2, 2, b"es2")
        )
        r = parse(data)
        self.assertTrue(r["packets"][0]["corrupted"])
        self.assertFalse(r["packets"][1]["corrupted"])
        self.assertTrue(r["packets"][1]["pes_start"])
        self.assertEqual(r["packets"][1]["pes_packets"], 2)  # closed at EOF
        self.assertFalse(r["packets"][2]["corrupted"])
        self.assertTrue(r["packets"][2]["continue_pes"])
        self.assertEqual(r["streams"][0]["bytes"], len(b"es1es2"))


class DurationTests(unittest.TestCase):
    def test_duration_uses_all_streams_and_rounds(self):
        data = (
            video_packet(0, b"v", pts=100000) +
            pva_packet(2, 0, pes_packet(500000, b"a")) +
            video_packet(1, b"v2", pts=300000)
        )
        r = parse(data)
        self.assertEqual(r["duration"], round((500000 - 100000) / 90000, 6))

    def test_duration_zero_with_single_timestamp(self):
        r = parse(video_packet(0, b"v", pts=123))
        self.assertEqual(r["duration"], 0.0)


class InputValidationTests(unittest.TestCase):
    def test_empty_and_short_inputs(self):
        for bad in (b"", b"AV", b"AV\x01\x00"):
            with self.assertRaises(PvaError):
                parse(bad)

    def test_non_bytes_input(self):
        with self.assertRaises(PvaError):
            parse("not bytes")

    def test_syncword_only_in_garbage(self):
        with self.assertRaises(PvaError):
            parse(b"definitely not a pva file")


if __name__ == "__main__":
    unittest.main()
