import pathlib
import struct
import unittest
import zlib

from smjpegkit.smjpeg import (
    MAX_COMMENT_BYTES,
    MAX_STEP_INDEX,
    SmjpegError,
    _decode_apcm,
    parse,
)

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


def header_chunk(tag, body=b""):
    return tag + struct.pack(">I", len(body)) + body


def data_chunk(tag, pts_ms, payload):
    return tag + struct.pack(">II", pts_ms, len(payload)) + payload


def file_header(version=0, duration_ms=0):
    return b"\x00\x0aSMJPEG" + struct.pack(">II", version, duration_ms)


def vid_header(declared_frames=1, width=320, height=240, codec=b"JFIF"):
    return header_chunk(b"_VID", struct.pack(">IHH", declared_frames, width, height) + codec)


def snd_header(rate=22050, bits=16, channels=2, codec=b"APCM", compact=True, extra=b""):
    if compact:
        # Loki 8-byte layout: uint16 rate, bits, channels, 4-byte codec.
        body = struct.pack(">HBB", rate, bits, channels) + codec + extra
    else:
        # Classic 12-byte layout: uint32 rate, bits, channels, 4-byte codec.
        body = struct.pack(">IBB", rate, bits, channels) + codec + extra
    return header_chunk(b"_SND", body)


def build(chunks, duration_ms=0, version=0):
    return file_header(version, duration_ms) + b"".join(chunks) + b"HEND"


class FixtureTests(unittest.TestCase):
    def test_schema_smoke(self):
        r = parse((EX / "av_apcm.mjpg").read_bytes())
        for k in ("version", "duration", "comment", "frames", "streams", "packets"):
            self.assertIn(k, r)

    def test_bad_magic(self):
        with self.assertRaises(SmjpegError):
            parse(b"NOT_SMJPEG_STREAM")

    def test_av_apcm_fixture(self):
        r = parse((EX / "av_apcm.mjpg").read_bytes())
        self.assertEqual(r["version"], 0)
        self.assertEqual(r["duration"], 0.132)
        self.assertEqual(r["comment"], "Loki intro clip")
        self.assertEqual(r["frames"], 4)

        video, audio = r["streams"]
        self.assertEqual(video["kind"], "video")
        self.assertEqual(video["codec"], "mjpeg")
        self.assertEqual((video["width"], video["height"]), (320, 240))
        self.assertEqual(video["declared_frames"], 2)
        self.assertEqual(video["packets"], 2)
        self.assertEqual(video["bytes"], 42)
        self.assertEqual(video["crc32"], 0x2BEF8C64)

        self.assertEqual(audio["kind"], "audio")
        self.assertEqual(audio["codec"], "adpcm_ima_smjpeg")
        self.assertEqual(audio["sample_rate"], 22050)
        self.assertEqual(audio["channels"], 2)
        self.assertEqual(audio["packets"], 2)
        self.assertEqual(audio["bytes"], 30)
        self.assertEqual(audio["pcm16_crc32"], 0x8A7B549A)

        pts = [(p["stream"], p["pts_ms"], p["size"]) for p in r["packets"]]
        self.assertEqual(pts, [(0, 0, 22), (1, 0, 16), (0, 66, 20), (1, 66, 14)])
        for packet in r["packets"]:
            self.assertIsInstance(packet["crc32"], int)

    def test_av_apcm_crc_matches_payloads(self):
        data = (EX / "av_apcm.mjpg").read_bytes()
        r = parse(data)
        video, audio = r["streams"]
        video_payloads = bytes()
        audio_payloads = bytes()
        # Re-walk the file to grab the raw payloads and validate every CRC.
        offset = 16
        while data[offset:offset + 4] != b"HEND":
            length = struct.unpack_from(">I", data, offset + 4)[0]
            offset += 8 + length
        offset += 4
        while data[offset:offset + 4] != b"DONE":
            tag = data[offset:offset + 4]
            pts, size = struct.unpack_from(">II", data, offset + 4)
            payload = data[offset + 12:offset + 12 + size]
            packet = next(p for p in r["packets"]
                          if p["pts_ms"] == pts and p["size"] == size)
            self.assertEqual(packet["crc32"], zlib.crc32(payload))
            if tag == b"vidD":
                video_payloads += payload
            else:
                audio_payloads += payload
            offset += 12 + size
        self.assertEqual(video["crc32"], zlib.crc32(video_payloads))
        self.assertEqual(audio["crc32"], zlib.crc32(audio_payloads))

    def test_pcm_fixture(self):
        r = parse((EX / "audio_pcm.mjpg").read_bytes())
        self.assertEqual(r["duration"], 0.02)
        self.assertEqual(r["comment"], "")
        self.assertEqual(r["frames"], 2)
        (audio,) = r["streams"]
        self.assertEqual(audio["codec"], "pcm_s16le")
        self.assertEqual(audio["sample_rate"], 16000)
        self.assertEqual(audio["channels"], 1)
        self.assertEqual(audio["packets"], 2)
        self.assertEqual(audio["bytes"], 20)
        # PCM payloads are already little-endian signed 16-bit samples.
        self.assertEqual(audio["crc32"], audio["pcm16_crc32"])
        self.assertEqual(audio["pcm16_crc32"], 0x561C5FDE)
        self.assertEqual(
            [(p["pts_ms"], p["size"]) for p in r["packets"]],
            [(0, 12), (10, 8)],
        )


class DecoderTests(unittest.TestCase):
    def test_stereo_packet_high_nibble_first_and_resets(self):
        payload = bytes.fromhex("00780f00feac16003a7e91c458f02b86")
        first = _decode_apcm(payload, 2)
        second = _decode_apcm(payload, 2)
        self.assertEqual(len(first), 16)  # 8 body bytes -> 8 interleaved pairs
        self.assertEqual(first, second)   # frame headers reset state per packet
        # Even output positions are left-channel samples (high nibbles) and odd
        # positions right-channel samples (low nibbles), starting from the
        # frame-header predictors (left 120 / right -340).
        self.assertEqual(first[0], 145)      # left:  predictor 120, first nibble 0x3
        self.assertEqual(first[1], -377)     # right: predictor -340, first nibble 0xa
        self.assertEqual(first[2], 197)      # next left sample
        self.assertEqual(first[3], -465)     # next right sample

    def test_mono_packet_two_nibbles_per_byte(self):
        # Two bytes of 0x77: high nibble (7) is decoded before low nibble (7),
        # and the evolving predictor proves nibble order within a byte.
        samples = _decode_apcm(struct.pack(">hBB", 0, 0, 0) + b"\x77\x77", 1)
        self.assertEqual(samples, [11, 41, 104, 240])
        # 0x70 only carries a high nibble; the low nibble 0 still decodes too,
        # giving two samples per byte.
        self.assertEqual(
            _decode_apcm(struct.pack(">hBB", 0, 0, 0) + b"\x70", 1),
            [11, 13],
        )

    def test_step_index_out_of_range(self):
        bad = struct.pack(">hBB", 0, MAX_STEP_INDEX + 1, 0)
        with self.assertRaises(SmjpegError):
            _decode_apcm(bad + b"\x00", 1)

    def test_truncated_apcm_header(self):
        with self.assertRaises(SmjpegError):
            _decode_apcm(struct.pack(">hB", 0, 0), 1)


class HeaderTests(unittest.TestCase):
    def test_extension_header_is_skipped(self):
        chunks = [
            header_chunk(b"_XYZ", b"\x01\x02\x03\x04"),
            snd_header(rate=8000, channels=1, codec=b"NONE"),
        ]
        r = parse(build(chunks) + data_chunk(b"sndD", 0, b"\x00\x01"))
        self.assertEqual(r["frames"], 1)
        self.assertEqual(r["streams"][0]["sample_rate"], 8000)

    def test_comment_length_limit(self):
        oversized = b"x" * (MAX_COMMENT_BYTES + 1)
        chunks = [header_chunk(b"_TXT", oversized), snd_header(codec=b"NONE")]
        with self.assertRaises(SmjpegError):
            parse(build(chunks))

    def test_long_sound_extension_header(self):
        hdr = snd_header(rate=44100, channels=2, codec=b"APCM", compact=False,
                         extra=b"\x00" * 6)
        r = parse(build([hdr]) + data_chunk(b"sndD", 0, struct.pack(">hBB", 1, 1, 0)
                                            + struct.pack(">hBB", 2, 2, 0) + b"\x11"))
        audio = r["streams"][0]
        self.assertEqual(audio["sample_rate"], 44100)
        self.assertEqual(audio["channels"], 2)

    def test_txt_without_nul_terminator(self):
        chunks = [header_chunk(b"_TXT", b"hello"), snd_header(codec=b"NONE")]
        r = parse(build(chunks) + data_chunk(b"sndD", 0, b"\x00\x00"))
        self.assertEqual(r["comment"], "hello")

    def test_txt_invalid_utf8_raises_smjpeg_error(self):
        chunks = [header_chunk(b"_TXT", b"\xff\xfe\xfd"), snd_header(codec=b"NONE")]
        with self.assertRaises(SmjpegError):
            parse(build(chunks))

    def test_truncated_vid_header_body(self):
        chunks = [header_chunk(b"_VID", b"\x00" * 4), snd_header(codec=b"NONE")]
        with self.assertRaises(SmjpegError):
            parse(build(chunks))

    def test_truncated_snd_header_body(self):
        chunks = [header_chunk(b"_SND", b"\x00" * 5)]
        with self.assertRaises(SmjpegError):
            parse(build(chunks))

    def test_video_only_file(self):
        frame = b"\xff\xd8jpeg\xff\xd9"
        data = build([vid_header(declared_frames=1, width=16, height=8)])
        data += data_chunk(b"vidD", 5, frame) + b"DONE"
        r = parse(data)
        self.assertEqual(r["frames"], 1)
        self.assertEqual(r["packets"][0]["stream"], 0)
        self.assertEqual(r["streams"][0]["kind"], "video")

    def test_audio_first_stream_index(self):
        data = build([snd_header(codec=b"NONE")])
        data += data_chunk(b"sndD", 0, struct.pack("<h", 7)) + b"DONE"
        r = parse(data)
        self.assertEqual(r["packets"][0]["stream"], 0)
        self.assertEqual(r["streams"][0]["kind"], "audio")


class ErrorTests(unittest.TestCase):
    def _valid(self):
        return build([vid_header(), snd_header()])

    def test_short_file(self):
        with self.assertRaises(SmjpegError):
            parse(b"\x00\x0aSMJPEG\x00")

    def test_missing_hend(self):
        data = file_header() + header_chunk(b"_SND", b"\x00" * 8)
        with self.assertRaises(SmjpegError):
            parse(data)

    def test_duplicate_video_stream(self):
        with self.assertRaises(SmjpegError):
            parse(build([vid_header(), vid_header(), snd_header()]))

    def test_duplicate_audio_stream(self):
        with self.assertRaises(SmjpegError):
            parse(build([snd_header(), snd_header()]))

    def test_no_stream_declared(self):
        with self.assertRaises(SmjpegError):
            parse(build([header_chunk(b"_TXT", b"hi")]))

    def test_unknown_video_codec(self):
        with self.assertRaises(SmjpegError):
            parse(build([vid_header(codec=b"XXXX"), snd_header(codec=b"NONE")]))

    def test_unknown_audio_codec(self):
        with self.assertRaises(SmjpegError):
            parse(build([snd_header(codec=b"ZZZZ")]))

    def test_invalid_channel_count(self):
        with self.assertRaises(SmjpegError):
            parse(build([snd_header(channels=3, codec=b"APCM")]))

    def test_orphan_video_packet(self):
        data = build([snd_header(codec=b"NONE")]) + data_chunk(b"vidD", 0, b"x")
        with self.assertRaises(SmjpegError):
            parse(data)

    def test_orphan_audio_packet(self):
        data = build([vid_header()]) + data_chunk(b"sndD", 0, b"\x00\x00")
        with self.assertRaises(SmjpegError):
            parse(data)

    def test_truncated_header_chunk_payload(self):
        data = file_header() + b"_SND" + struct.pack(">I", 8) + b"\x00"
        with self.assertRaises(SmjpegError):
            parse(data)

    def test_truncated_data_chunk_payload(self):
        data = self._valid() + b"sndD" + struct.pack(">II", 0, 16) + b"\x00\x00"
        with self.assertRaises(SmjpegError):
            parse(data)

    def test_truncated_data_chunk_header(self):
        data = self._valid() + b"sndD" + struct.pack(">I", 0)
        with self.assertRaises(SmjpegError):
            parse(data)

    def test_unknown_data_tag(self):
        data = self._valid() + b"xxxx" + struct.pack(">II", 0, 1) + b"y"
        with self.assertRaises(SmjpegError):
            parse(data)

    def test_bad_step_index_via_parse(self):
        bad_header = struct.pack(">hBB", 0, 89, 0)
        data = build([snd_header(channels=1, codec=b"APCM")])
        data += data_chunk(b"sndD", 0, bad_header + b"\x00")
        with self.assertRaises(SmjpegError):
            parse(data)

    def test_odd_pcm_packet(self):
        data = build([snd_header(channels=1, codec=b"NONE")])
        data += data_chunk(b"sndD", 0, b"\x01")
        with self.assertRaises(SmjpegError):
            parse(data)

    def test_done_ends_stream(self):
        payload = struct.pack("<2h", 12, -34)
        data = build([snd_header(channels=1, codec=b"NONE")])
        data += data_chunk(b"sndD", 0, payload) + b"DONE" + b"trailing garbage"
        r = parse(data)
        self.assertEqual(r["frames"], 1)
        self.assertEqual(r["streams"][0]["bytes"], 4)


if __name__ == "__main__":
    unittest.main()
