import pathlib
import struct
import unittest
import zlib

from pvakit.pva import PvaError, parse

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


def pva_packet(sid, counter, flags, payload, reserved=0x55):
    return b"AV" + bytes((sid, counter, reserved, flags)) + struct.pack(">H", len(payload)) + payload


def video_packet(counter, pts=None, pre=0, post=0, body=b""):
    flags = (pre << 2) | post
    payload = b""
    if pts is not None:
        flags |= 0x10
        payload += struct.pack(">I", pts)
    payload += body
    return pva_packet(1, counter, flags, payload)


def pes_pts_bytes(pts):
    """Encode a 33-bit PTS into the five MPEG-2 marker-bit bytes."""
    return bytes((
        0x21 | (((pts >> 30) & 0x07) << 1),
        (pts >> 22) & 0xFF,
        0x01 | (((pts >> 15) & 0x7F) << 1),
        (pts >> 7) & 0xFF,
        0x01 | ((pts & 0x7F) << 1),
    ))


def audio_pes_packet(counter, pts, es, pes_sid=0xC0, pes_len=None):
    pts_field = pes_pts_bytes(pts)
    header_data = pts_field
    head = b"\x00\x00\x01" + bytes((pes_sid,))
    # PES packet_length counts the bytes following the length field: two
    # PES-flag bytes, the one header-data-length byte, the optional header
    # data and the elementary stream bytes.  An explicit 0 means unbounded.
    if pes_len is None:
        pes_len = 3 + len(header_data) + len(es)
    head += struct.pack(">H", pes_len) + b"\x80\x80" + bytes((len(header_data),)) + header_data
    return pva_packet(2, counter, 0x00, head + es)


def audio_continuation(counter, es):
    return pva_packet(2, counter, 0x00, es)


class ExampleFileTests(unittest.TestCase):
    def test_video_pts(self):
        r = parse((EX / "video_pts.pva").read_bytes())
        self.assertEqual(r["frames"], 3)
        self.assertEqual(r["resync_bytes"], 0)
        self.assertEqual(r["duration"], 1.0)
        self.assertEqual([s["kind"] for s in r["streams"]], ["video"])

        pkts = r["packets"]
        self.assertEqual([p["counter"] for p in pkts], [0, 1, 2])
        # 32-bit 90 kHz PTS prefixes, second packet is a PTS-less continuation
        self.assertEqual(pkts[0]["pts"], 90000)
        self.assertIsNone(pkts[1]["pts"])
        self.assertEqual(pkts[2]["pts"], 180000)
        # pre/post byte counts packed in the flags nibble
        self.assertEqual((pkts[0]["pre_bytes"], pkts[0]["post_bytes"]), (1, 2))
        self.assertEqual((pkts[1]["pre_bytes"], pkts[1]["post_bytes"]), (0, 0))
        self.assertEqual((pkts[2]["pre_bytes"], pkts[2]["post_bytes"]), (3, 0))
        # PTS prefix is stripped from the elementary stream size
        self.assertEqual(pkts[0]["size"], 17)
        self.assertEqual(pkts[1]["size"], 19)
        self.assertEqual(pkts[2]["size"], 19)
        # crc32 is over the ES bytes only
        self.assertEqual(pkts[0]["crc32"], "%08x" % (zlib.crc32(b"MPEG2_SEQ_HDR_001") & 0xFFFFFFFF))

    def test_av_pes_split(self):
        r = parse((EX / "av_pes_split.pva").read_bytes())
        self.assertEqual(r["frames"], 5)
        self.assertEqual(r["resync_bytes"], 0)
        self.assertEqual(r["duration"], 1.04)  # 183600 - 90000 over 90 kHz
        self.assertEqual([s["kind"] for s in r["streams"]], ["video", "audio"])

        audio = [p for p in r["packets"] if p["stream"] == "audio"]
        self.assertEqual(len(audio), 3)
        # New PES with 33-bit PTS, then a continuation, then a fresh PES
        self.assertEqual(audio[0]["pts"], 93600)
        self.assertFalse(audio[0]["continue_pes"])
        self.assertEqual(audio[0]["pes_sid"], 0xC0)
        self.assertEqual(audio[1]["pts"], 93600)  # PTS inherited across packets
        self.assertTrue(audio[1]["continue_pes"])
        self.assertEqual(audio[2]["pts"], 183600)
        self.assertFalse(audio[2]["continue_pes"])
        # no damaged packet in the clean example
        self.assertFalse(any(p["recovered"] for p in audio))

        video = [p for p in r["packets"] if p["stream"] == "video"]
        self.assertEqual([p["pts"] for p in video], [90000, 180000])


class VideoParsingTests(unittest.TestCase):
    def test_pre_post_flag_combinations(self):
        stream = b"".join([
            video_packet(0, pts=45000, pre=0, post=0, body=b"A"),
            video_packet(1, pts=45001, pre=1, post=0, body=b"B"),
            video_packet(2, pts=45002, pre=0, post=1, body=b"C"),
            video_packet(3, pts=45003, pre=2, post=3, body=b"D"),
            video_packet(4, pts=None, pre=3, post=3, body=b"E"),
        ])
        r = parse(stream)
        self.assertEqual(
            [(p["pre_bytes"], p["post_bytes"]) for p in r["packets"]],
            [(0, 0), (1, 0), (0, 1), (2, 3), (3, 3)],
        )
        self.assertEqual([p["pts"] for p in r["packets"]][:4],
                         [45000, 45001, 45002, 45003])
        self.assertIsNone(r["packets"][4]["pts"])
        # no PTS prefix on the last packet: body stays intact
        self.assertEqual(r["packets"][4]["size"], 1)

    def test_32bit_pts_full_range(self):
        max_pts = (1 << 32) - 1
        r = parse(video_packet(7, pts=max_pts, body=b"X") + video_packet(8, pts=0, body=b"Y"))
        self.assertEqual(r["packets"][0]["pts"], max_pts)
        self.assertEqual(r["packets"][1]["pts"], 0)

    def test_stream_crc_concatenates_es_bytes(self):
        r = parse(video_packet(0, pts=10, body=b"abc") + video_packet(1, pts=20, body=b"de"))
        video_summary = r["streams"][0]
        self.assertEqual(video_summary["bytes"], 5)
        self.assertEqual(video_summary["crc32"], "%08x" % (zlib.crc32(b"abcde") & 0xFFFFFFFF))


class AudioPesTests(unittest.TestCase):
    def test_33bit_pes_pts_roundtrip(self):
        pts = (1 << 33) - 1  # maximum 33-bit value
        r = parse(audio_pes_packet(0, pts, b"frame"))
        self.assertEqual(r["packets"][0]["pts"], pts)
        self.assertFalse(r["packets"][0]["continue_pes"])
        self.assertEqual(r["packets"][0]["size"], 5)

    def test_continuation_survives_interleaved_video(self):
        stream = b"".join([
            audio_pes_packet(0, 90000, b"AAAA"),
            video_packet(0, pts=90005, body=b"V"),
            audio_continuation(1, b"BBBB"),
            video_packet(1, pts=90009, body=b"W"),
            audio_continuation(2, b"CCCC"),
        ])
        r = parse(stream)
        audio = [p for p in r["packets"] if p["stream"] == "audio"]
        self.assertEqual([p["continue_pes"] for p in audio], [False, True, True])
        # PTS is inherited by every fragment of the same PES
        self.assertEqual([p["pts"] for p in audio], [90000, 90000, 90000])
        self.assertEqual([p["size"] for p in audio], [4, 4, 4])
        # the intervening video packets do not touch audio state
        self.assertEqual([p["stream"] for p in r["packets"]],
                         ["audio", "video", "audio", "video", "audio"])

    def test_new_pes_starts_after_continuation(self):
        stream = (
            audio_pes_packet(0, 90000, b"AA")
            + audio_continuation(1, b"BB")
            + audio_pes_packet(2, 180000, b"CC")
        )
        r = parse(stream)
        audio = r["packets"]
        self.assertEqual([p["continue_pes"] for p in audio], [False, True, False])
        self.assertEqual([p["pts"] for p in audio], [90000, 90000, 180000])

    def test_corrupted_audio_start_recovers(self):
        # The very first audio packet should open a PES but has a damaged
        # start code: it must be reported as recovered instead of aborting,
        # and the following valid PES is still demuxed.
        damaged = pva_packet(2, 0, 0x00, b"\x00\x00\x00\x00garbage-start")
        resumed = audio_pes_packet(1, 180000, b"next")
        r = parse(damaged + resumed)
        audio = r["packets"]
        self.assertEqual(len(audio), 2)
        self.assertTrue(audio[0]["recovered"])
        self.assertEqual(audio[0]["size"], 0)
        self.assertIsNone(audio[0]["pts"])
        # demuxer re-synchronises and processes the following valid PES
        self.assertFalse(audio[1]["recovered"])
        self.assertEqual(audio[1]["pts"], 180000)
        self.assertEqual(audio[1]["size"], 4)

    def test_recovery_then_continuation_state(self):
        damaged = pva_packet(2, 0, 0x00, b"\xde\xad\xbe\xef-no-prefix")
        good = audio_pes_packet(1, 90000, b"AA")
        frag = audio_continuation(2, b"BB")
        r = parse(damaged + good + frag)
        audio = r["packets"]
        self.assertTrue(audio[0]["recovered"])
        self.assertFalse(audio[1]["recovered"])
        self.assertFalse(audio[1]["continue_pes"])
        self.assertTrue(audio[2]["continue_pes"])
        self.assertEqual(audio[2]["pts"], 90000)
        self.assertEqual(r["streams"][0]["bytes"], 4)

    def test_corrupted_start_after_continued_pes(self):
        # First PES + one fragment, then a counter discontinuity carrying a
        # damaged start code: it must be flagged as recovered, and the next
        # valid PES still demuxes normally.
        stream = (
            audio_pes_packet(0, 90000, b"AA")
            + audio_continuation(1, b"BB")
            + pva_packet(2, 5, 0x00, b"\x00\x00\x01\x00damaged")
            + audio_pes_packet(6, 270000, b"CC")
        )
        r = parse(stream)
        audio = r["packets"]
        self.assertEqual([p["continue_pes"] for p in audio],
                         [False, True, False, False])
        self.assertTrue(audio[2]["recovered"])
        self.assertIsNone(audio[2]["pts"])
        self.assertEqual(audio[2]["size"], 0)
        self.assertFalse(audio[3]["recovered"])
        self.assertEqual(audio[3]["pts"], 270000)

    def test_counter_wrap_keeps_continuation(self):
        # A continuation packet whose counter wraps 255 -> 0 must not be
        # mistaken for a damaged PES start.
        stream = (
            audio_pes_packet(255, 90000, b"AA")
            + pva_packet(2, 0, 0x00, b"BB")
        )
        r = parse(stream)
        audio = r["packets"]
        self.assertFalse(audio[0]["recovered"])
        self.assertTrue(audio[1]["continue_pes"])
        self.assertFalse(audio[1]["recovered"])
        self.assertEqual(audio[1]["pts"], 90000)

    def test_pes_length_trims_oversized_fragment(self):
        # First PES announces exactly 3 ES bytes but its PVA packet carries
        # five; the declared PES length trims it, then a fresh PES starts.
        first = audio_pes_packet(0, 90000, b"12345", pes_len=3 + 5 + 3)
        nxt = audio_pes_packet(1, 90090, b"789")
        r = parse(first + nxt)
        audio = r["packets"]
        self.assertEqual([p["size"] for p in audio], [3, 3])
        self.assertEqual([p["continue_pes"] for p in audio], [False, False])

    def test_unbounded_pes_length(self):
        # packet_length 0 means the PES continues until the next start code.
        first = audio_pes_packet(0, 90000, b"AA", pes_len=0)
        frag = audio_continuation(1, b"BB")
        nxt = audio_pes_packet(2, 180000, b"CC")
        r = parse(first + frag + nxt)
        audio = r["packets"]
        self.assertEqual([p["size"] for p in audio], [2, 2, 2])
        self.assertEqual([p["continue_pes"] for p in audio], [False, True, False])
        self.assertEqual([p["pts"] for p in audio], [90000, 90000, 180000])


class ResyncTests(unittest.TestCase):
    def test_leading_garbage_is_counted(self):
        garbage = b"\xff\xee\xdd\xcc"
        r = parse(garbage + video_packet(0, pts=90000, body=b"ok"))
        self.assertEqual(r["resync_bytes"], len(garbage))
        self.assertEqual(r["frames"], 1)

    def test_garbage_between_packets_is_counted(self):
        middle = b"ZZZ"
        stream = video_packet(0, pts=90000, body=b"a") + middle + video_packet(1, pts=90001, body=b"b")
        r = parse(stream)
        self.assertEqual(r["resync_bytes"], len(middle))
        self.assertEqual(r["frames"], 2)

    def test_false_av_magic_resyncs(self):
        # "AV" followed by an illegal stream id must not be accepted
        fake = b"AV" + bytes((9, 0, 0x55, 0)) + struct.pack(">H", 4) + b"junk"
        r = parse(fake + video_packet(0, pts=1, body=b"ok"))
        self.assertEqual(r["frames"], 1)
        self.assertEqual(r["resync_bytes"], len(fake))

    def test_trailing_garbage_is_counted(self):
        tail = b"\x01\x02\x03"
        r = parse(video_packet(0, pts=1, body=b"ok") + tail)
        self.assertEqual(r["resync_bytes"], len(tail))
        self.assertEqual(r["frames"], 1)

    def test_resync_with_av_interleave_and_audio_recovery(self):
        garbage = b"\x10\x20\x30"
        stream = b"".join([
            garbage,
            audio_pes_packet(0, 90000, b"AA"),
            video_packet(0, pts=90001, body=b"V"),
            pva_packet(2, 9, 0x00, b"\x00\x00\x01\x00bad"),  # counter jump
            audio_pes_packet(10, 180000, b"CC"),
            audio_continuation(11, b"DD"),
        ])
        r = parse(stream)
        self.assertEqual(r["resync_bytes"], len(garbage))
        kinds = [p["stream"] for p in r["packets"]]
        self.assertEqual(kinds, ["audio", "video", "audio", "audio", "audio"])
        damaged = r["packets"][2]
        self.assertTrue(damaged["recovered"])
        # a valid PES after recovery, then an ordinary continuation fragment
        fresh, tail = r["packets"][3], r["packets"][4]
        self.assertFalse(fresh["recovered"])
        self.assertEqual(fresh["pts"], 180000)
        self.assertFalse(tail["recovered"])
        self.assertTrue(tail["continue_pes"])


class ErrorTests(unittest.TestCase):
    def test_bad_stream(self):
        with self.assertRaises(PvaError):
            parse(b"NOT_PVA_STREAM_DATA")

    def test_truncated_header(self):
        with self.assertRaises(PvaError):
            parse(b"AV\x01")

    def test_truncated_payload(self):
        pkt = video_packet(0, pts=90000, body=b"abcdef")
        with self.assertRaises(PvaError):
            parse(pkt[:-3])

    def test_rejects_non_bytes(self):
        with self.assertRaises(PvaError):
            parse("AV")


if __name__ == "__main__":
    unittest.main()
