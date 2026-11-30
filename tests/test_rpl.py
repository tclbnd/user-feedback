import pathlib
import struct
import unittest
import zlib

from rplkit.rpl import RplError, parse

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


def _build_rpl(
    *,
    vfmt=130,
    width=160,
    height=120,
    bpp=16,
    fps="15.0",
    audio_format="0",
    sample_rate=0,
    channels=0,
    audio_line="0",
    frames_per_chunk=1,
    chunks=(),
    newline="\n",
    audio_only=(),
):
    """Build a synthetic RPL from chunk descriptors.

    ``chunks`` is an iterable of ``(video_bytes, audio_bytes)`` tuples.  The
    returned bytes use a real catalog so the parser sees a self-consistent
    file (last-chunk index is ``len(chunks) - 1``).

    ``audio_only`` is an iterable of audio blobs appended as keyframe-less
    chunks; alternating entries use the ``offset, audio`` and
    ``offset; audio`` catalog spellings.
    """
    catalog = []
    body = bytearray()
    entries = [(video, audio, False) for video, audio in chunks]
    for index, audio in enumerate(audio_only):
        entries.append((b"", audio, index % 2 == 1))
    header = [
        "ARMovie",
        "Synthetic",
        "2024 Test",
        "Author",
        str(vfmt),
        str(width),
        str(height),
        str(bpp),
        fps,
        audio_format,
        str(sample_rate),
        str(channels),
        audio_line,
        str(frames_per_chunk),
        str(len(entries) - 1),
        "0",
        "0",
        "00000000",  # catalog offset placeholder, patched below
        "0",
        "0",
        "0",
    ]
    newline = newline.encode()
    # Reserve a fixed-width catalog offset so the header size stays stable.
    header_blob = newline.join(line.encode("latin1") for line in header) + newline
    offset = len(header_blob)
    for video, audio, semicolon_only in entries:
        here = offset + len(body)
        if not video:
            if semicolon_only:
                catalog.append("%d; %d" % (here, len(audio)))
            else:
                catalog.append("%d, %d" % (here, len(audio)))
        else:
            catalog.append("%d, %d; %d" % (here, len(video), len(audio)))
        body += video
        body += audio
    header[17] = "%08d" % (offset + len(body))
    header_blob = newline.join(line.encode("latin1") for line in header) + newline
    assert len(header_blob) == offset, "header width drifted"
    catalog_blob = newline.join(line.encode("latin1") for line in catalog) + newline
    return bytes(header_blob + body) + catalog_blob


def _escape124_video(*frames):
    """Pack ``(flags, data)`` frames into an Escape 124 video payload."""
    out = bytearray()
    for flags, data in frames:
        out += struct.pack("<II", flags, len(data) + 8)
        out += data
    return bytes(out)


class RplTests(unittest.TestCase):
    def test_video_only(self):
        r = parse((EX / "escape130_video.rpl").read_bytes())
        self.assertEqual(r["frames_per_chunk"], 1)
        self.assertEqual(r["streams"][0]["width"], 160)
        self.assertGreaterEqual(r["chunks"], 1)

    def test_bad_sig(self):
        with self.assertRaises(RplError):
            parse(b"NOT_RPL_FILE\n")

    def test_escape130_counts_last_chunk_and_all_frames(self):
        r = parse((EX / "escape130_video.rpl").read_bytes())
        # Header line 14 is the last-chunk *index*; the real count is one more.
        self.assertEqual(r["chunks"], 3)
        self.assertEqual(r["frames"], 3)
        self.assertEqual([p["pts"] for p in r["packets"]], [0, 1, 2])
        self.assertEqual([p["chunk"] for p in r["packets"]], [0, 1, 2])
        self.assertEqual([p["size"] for p in r["packets"]], [14, 14, 14])
        self.assertAlmostEqual(r["duration"], 0.2, places=6)

    def test_fractional_fps_is_reduced_exactly(self):
        r = parse((EX / "escape124_av.rpl").read_bytes())
        video = r["streams"][0]
        self.assertEqual(video["fps"], [2997, 100])
        self.assertEqual(video["bpp"], 24)

    def test_escape124_splits_multi_frame_chunks(self):
        r = parse((EX / "escape124_av.rpl").read_bytes())
        self.assertEqual(r["chunks"], 2)
        self.assertEqual(r["frames_per_chunk"], 2)
        self.assertEqual(r["frames"], 4)
        video = [p for p in r["packets"] if p["stream"] == "video"]
        self.assertEqual([p["pts"] for p in video], [0, 1, 2, 3])
        self.assertEqual([p["chunk"] for p in video], [0, 0, 1, 1])
        self.assertEqual([p["size"] for p in video], [10, 15, 14, 10])
        self.assertTrue(all(p["size"] < 17 for p in video))

    def test_escape124_audio_stream_and_cumulative_bit_pts(self):
        r = parse((EX / "escape124_av.rpl").read_bytes())
        audio = [s for s in r["streams"] if s["kind"] == "audio"]
        self.assertEqual(len(audio), 1)
        self.assertEqual(audio[0]["codec"], "adpcm_ima_escape")
        self.assertEqual(audio[0]["sample_rate"], 22050)
        self.assertEqual(audio[0]["channels"], 2)
        self.assertEqual(audio[0]["bpp"], 4)
        self.assertEqual(audio[0]["bitrate"], 22050 * 2 * 4)
        packets = [p for p in r["packets"] if p["stream"] == "audio"]
        self.assertEqual([p["pts"] for p in packets], [0, 17 * 8])
        self.assertEqual([p["chunk"] for p in packets], [0, 1])
        self.assertEqual(audio[0]["bytes"], 17 + 22)

    def test_stream_bytes_match_packet_sizes(self):
        for name in ("escape130_video.rpl", "escape124_av.rpl"):
            r = parse((EX / name).read_bytes())
            for stream in r["streams"]:
                packets = [p for p in r["packets"] if p["stream"] == stream["kind"]]
                self.assertEqual(stream["bytes"], sum(p["size"] for p in packets))

    def test_packet_crcs_cover_frame_payloads(self):
        r = parse((EX / "escape124_av.rpl").read_bytes())
        video = [p for p in r["packets"] if p["stream"] == "video"]
        self.assertEqual(video[0]["crc32"], "%08x" % (zlib.crc32(b"E124_C0_F0") & 0xFFFFFFFF))
        self.assertEqual(
            video[1]["crc32"], "%08x" % (zlib.crc32(b"E124_C0_F1_LONG") & 0xFFFFFFFF)
        )
        audio = [p for p in r["packets"] if p["stream"] == "audio"]
        self.assertEqual(
            audio[0]["crc32"], "%08x" % (zlib.crc32(b"ADPCM_AUD_CHUNK_0") & 0xFFFFFFFF)
        )

    def test_pure_audio_chunk_without_keyframe_row(self):
        # Keyframe-less catalog entries "offset, audio_size" and
        # "offset; audio_size" carry no video part and are audio-only chunks.
        data = _build_rpl(
            vfmt=0,
            width=0,
            height=0,
            bpp=0,
            audio_format="101 escape",
            sample_rate=8000,
            channels=1,
            audio_line="0 adpcm",
            audio_only=[b"aaaa", b"bbbbbb"],
        )
        r = parse(data)
        self.assertEqual(r["chunks"], 2)
        self.assertEqual(r["frames"], 0)
        audio = [p for p in r["packets"] if p["stream"] == "audio"]
        self.assertEqual([p["size"] for p in audio], [4, 6])
        self.assertEqual([p["pts"] for p in audio], [0, 32])
        streams = [s for s in r["streams"] if s["kind"] == "audio"]
        self.assertEqual(len(streams), 1)
        self.assertEqual(streams[0]["bpp"], 4)
        self.assertFalse([s for s in r["streams"] if s["kind"] == "video"])

    def test_mixed_keyframe_and_pure_audio_catalog(self):
        data = _build_rpl(
            audio_format="101 escape",
            sample_rate=8000,
            channels=1,
            audio_line="0 adpcm",
            chunks=[(b"V0", b"A0")],
            audio_only=[b"A1only", b"A2only"],
        )
        r = parse(data)
        self.assertEqual(r["chunks"], 3)
        self.assertEqual(
            [(p["stream"], p["chunk"], p["size"]) for p in r["packets"]],
            [("video", 0, 2), ("audio", 0, 2), ("audio", 1, 6), ("audio", 2, 6)],
        )

    def test_audio_codec_hints(self):
        cases = {
            "101 escape": "adpcm_ima_escape",
            "5 acorn": "adpcm_ima_acorn",
            "4 vidc": "pcm_vidc",
            "1 s16le": "pcm_s16le",
            "2 unsigned": "pcm_u8",
            "3 signed": "pcm_s8",
        }
        for hint, expected in cases.items():
            data = _build_rpl(
                audio_format=hint,
                sample_rate=8000,
                channels=1,
                audio_line="8 pcm",
                chunks=[(b"x", b"a")],
            )
            r = parse(data)
            audio = [s for s in r["streams"] if s["kind"] == "audio"]
            self.assertEqual(len(audio), 1, hint)
            self.assertEqual(audio[0]["codec"], expected, hint)

    def test_audio_format_zero_has_no_audio_stream(self):
        r = parse((EX / "escape130_video.rpl").read_bytes())
        self.assertFalse([s for s in r["streams"] if s["kind"] == "audio"])

    def test_zero_audio_bits_defaults_to_four_bit_adpcm(self):
        data = _build_rpl(
            audio_format="101 escape",
            sample_rate=8000,
            channels=1,
            audio_line="0 adpcm",
            chunks=[(b"x", b"abc")],
        )
        r = parse(data)
        audio = [s for s in r["streams"] if s["kind"] == "audio"][0]
        self.assertEqual(audio["bpp"], 4)
        self.assertEqual(audio["bitrate"], 8000 * 1 * 4)

    def test_bad_catalog_offset(self):
        data = bytearray(_build_rpl(chunks=[(b"v", b"a")]))
        # Catalog offset points past EOF.
        data[-40:] = b"9" * 40
        with self.assertRaises(RplError):
            parse(bytes(data))

    def test_chunk_payload_extending_past_eof(self):
        good = _build_rpl(chunks=[(b"video", b"audio")])
        # Replace the catalog with an entry whose video size runs past EOF.
        catalog_offset = int(good.split(b"\n")[17])
        payload_region = good[:catalog_offset]
        forged = b"%d, 999999; 0\n" % (len(payload_region) - 10)
        with self.assertRaises(RplError):
            parse(payload_region + forged)

    def test_catalog_with_too_few_entries(self):
        good = _build_rpl(chunks=[(b"v1", b""), (b"v2", b"")])
        catalog_offset = int(good.split(b"\n")[17])
        with self.assertRaises(RplError):
            parse(good[:catalog_offset] + b"0, 2; 0\n")

    def test_escape124_truncated_frame(self):
        bad = _build_rpl(
            vfmt=124,
            chunks=[(struct.pack("<II", 1, 99) + b"short", b"")],
        )
        with self.assertRaises(RplError):
            parse(bad)

    def test_escape124_multi_frame_payload_roundtrip(self):
        payload = _escape124_video((1, b"KEY"), (0, b"DELTA"), (0, b"DELTA2"))
        data = _build_rpl(vfmt=124, fps="29.97", frames_per_chunk=3, chunks=[(payload, b"")])
        r = parse(data)
        video = [p for p in r["packets"] if p["stream"] == "video"]
        self.assertEqual([p["size"] for p in video], [3, 5, 6])
        self.assertEqual([p["pts"] for p in video], [0, 1, 2])
        self.assertEqual(r["frames"], 3)


if __name__ == "__main__":
    unittest.main()
