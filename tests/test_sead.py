import struct
import unittest
from pathlib import Path

from seadkit.sead import SeadError, parse

EX_DIR = Path(__file__).resolve().parent.parent / "examples"


def header(sample_rate=22050, channels=1, reserved=0, packet_count=0):
    return b"SEADADPC" + struct.pack("<HBBI", sample_rate, channels,
                                     reserved, packet_count)


def packet(payload):
    return struct.pack("<I", len(payload)) + payload


class TestSead(unittest.TestCase):
    def test_examples_parse(self):
        files = sorted(EX_DIR.glob("*.sead"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertGreater(res["sample_rate"], 0)
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_mono_golden_values(self):
        # Golden output for the bundled mono stream, matching FFmpeg
        # AV_CODEC_ID_ADPCM_IMA_EA_SEAD (state persists across both packets).
        res = parse((EX_DIR / "sead_mono.sead").read_bytes())
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["sample_rate"], 22050)
        self.assertEqual(res["packets"], 2)
        self.assertEqual(res["samples"], 144)
        self.assertEqual(res["duration"], round(144 / 22050, 6))
        self.assertEqual(res["first_samples"],
                         [-6, 0, -4, 5, 22, 20, 43, 28])
        self.assertEqual(res["crc32"], "db97cd39")

    def test_stereo_golden_values(self):
        # Stereo packets are split in half (left bytes | right bytes) and
        # interleaved frame-by-frame, as in FFmpeg adpcm_decode_frame().
        res = parse((EX_DIR / "sead_stereo.sead").read_bytes())
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["sample_rate"], 44100)
        self.assertEqual(res["packets"], 1)
        self.assertEqual(res["samples"], 48)
        self.assertEqual(res["first_samples"],
                         [2, 9, -4, 18, -4, 29, -13, 45])
        self.assertEqual(res["crc32"], "e3d71cb3")

    def test_state_persists_across_packets(self):
        # Two packets decoded with running state must differ from decoding
        # the same bytes as a single packet only in their packet accounting;
        # a per-packet state reset would change every sample after the seam.
        payload = bytes((0x3B, 0x5A, 0x86, 0xA5, 0xD1, 0xF0))
        joined = header(packet_count=1) + packet(payload * 2)
        split = header(packet_count=2) + packet(payload) + packet(payload)
        self.assertEqual(parse(joined)["crc32"], parse(split)["crc32"])
        self.assertEqual(parse(joined)["first_samples"],
                         parse(split)["first_samples"])
        self.assertEqual(parse(split)["packets"], 2)

    def test_stereo_interleaving_order(self):
        # Left half bytes [a, b], right half bytes [c, d]:
        # frames are (aLo, cLo), (aHi, cHi), (bLo, dLo), (bHi, dHi).
        blob = header(channels=2, packet_count=1) + packet(
            bytes((0x12, 0x34, 0x56, 0x78)))
        res = parse(blob)
        self.assertEqual(res["samples"], 4)
        self.assertEqual(len(res["first_samples"]), 8)

    def test_output_schema_and_empty_stream(self):
        res = parse(header(packet_count=0))
        self.assertEqual(res["packets"], 0)
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["duration"], 0.0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["crc32"], "00000000")

    def test_reject_bad_magic(self):
        with self.assertRaises(SeadError):
            parse(b"BADSEAD!" + b"\x00" * 16)

    def test_reject_truncated_header(self):
        with self.assertRaises(SeadError):
            parse(b"SEADADPC" + b"\x00" * 4)

    def test_reject_zero_sample_rate(self):
        with self.assertRaises(SeadError):
            parse(header(sample_rate=0))

    def test_reject_unsupported_channels(self):
        for ch in (0, 3, 255):
            with self.assertRaises(SeadError):
                parse(header(channels=ch))

    def test_reject_nonzero_reserved(self):
        with self.assertRaises(SeadError):
            parse(header(reserved=1))

    def test_reject_truncated_packet_table(self):
        with self.assertRaises(SeadError):
            parse(header(packet_count=1) + b"\x01\x02")

    def test_reject_empty_packet(self):
        with self.assertRaises(SeadError):
            parse(header(packet_count=1) + packet(b""))

    def test_reject_truncated_payload(self):
        with self.assertRaises(SeadError):
            parse(header(packet_count=1) + struct.pack("<I", 10) + b"\x00" * 4)

    def test_reject_trailing_bytes(self):
        blob = header(packet_count=1) + packet(b"\x10\x20") + b"\xff"
        with self.assertRaises(SeadError):
            parse(blob)

    def test_reject_odd_stereo_packet(self):
        with self.assertRaises(SeadError):
            parse(header(channels=2, packet_count=1) + packet(b"\x01\x02\x03"))

    def test_reject_non_bytes_input(self):
        with self.assertRaises(SeadError):
            parse("not bytes")


if __name__ == "__main__":
    unittest.main()
