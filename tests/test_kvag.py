import os
import struct
import unittest
import zlib

from kvagkit.kvag import KvagError, parse

EXAMPLES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples")
MONO = os.path.join(EXAMPLES, "ssi_mono.kvag")
STEREO = os.path.join(EXAMPLES, "ssi_stereo.kvag")


def make_file(payload, data_size=None, sample_rate=44100, channels=1, magic=b"KVAG"):
    """Build a synthetic .kvag blob; ``data_size`` defaults to len(payload)."""
    if data_size is None:
        data_size = len(payload)
    return magic + struct.pack("<IIH", data_size, sample_rate, channels - 1) + payload


def read(path):
    with open(path, "rb") as fh:
        return fh.read()


class TestExamples(unittest.TestCase):
    """Expected values confirmed against FFmpeg's kvag/ADPCM_IMA_SSI decoder."""

    def test_mono(self):
        info = parse(read(MONO))
        self.assertEqual(info["channels"], 1)
        self.assertEqual(info["sample_rate"], 44100)
        self.assertEqual(info["data_size"], 24)
        self.assertEqual(info["samples"], 48)
        self.assertEqual(info["duration"], 0.001088)
        self.assertEqual(info["peak"], 32768)
        self.assertEqual(info["first_samples"], [8, 25, 59, 94, 81, 85, 67, 29])
        self.assertEqual(info["crc32"], "7106de45")

    def test_stereo(self):
        info = parse(read(STEREO))
        self.assertEqual(info["channels"], 2)
        self.assertEqual(info["sample_rate"], 22050)
        self.assertEqual(info["data_size"], 32)
        self.assertEqual(info["samples"], 32)
        self.assertEqual(info["duration"], 0.001451)
        self.assertEqual(info["peak"], 4166)
        self.assertEqual(info["first_samples"], [3, -4, 10, -4, 24, 4, 22, 10])
        self.assertEqual(info["crc32"], "d7d56cfe")

    def test_returned_keys(self):
        info = parse(read(MONO))
        self.assertEqual(
            set(info),
            {"channels", "sample_rate", "data_size", "samples", "duration",
             "peak", "first_samples", "crc32"},
        )


class TestDecoding(unittest.TestCase):
    def test_silence(self):
        info = parse(make_file(b"\x00" * 8))
        self.assertEqual(info["samples"], 16)
        self.assertEqual(info["peak"], 0)
        self.assertEqual(info["first_samples"], [0] * 8)
        self.assertEqual(info["crc32"], format(zlib.crc32(bytes(32)) & 0xFFFFFFFF, "08x"))

    def test_high_nibble_first(self):
        # 0x01 -> nibbles 0 then 1. With predictor 0 the outputs are 0 then 1.
        info = parse(make_file(b"\x01\x00"))
        self.assertEqual(info["first_samples"], [0, 1, 1, 1])

    def test_step_growth(self):
        # A run of +7 nibbles walks the step table upward.
        info = parse(make_file(b"\x77" * 4))
        self.assertEqual(
            info["first_samples"], [11, 41, 104, 240, 533, 1164, 2521, 5431]
        )

    def test_negative_nibbles(self):
        # 0xF is the largest negative magnitude, so the signal dives downwards.
        info = parse(make_file(b"\xff" * 4))
        self.assertEqual(
            info["first_samples"], [-11, -41, -104, -240, -533, -1164, -2521, -5431]
        )

    def test_stereo_interleaving(self):
        # High nibble -> left, low nibble -> right, interleaved sample by sample.
        info = parse(make_file(b"\x01\x00", channels=2))
        self.assertEqual(info["channels"], 2)
        self.assertEqual(info["samples"], 2)
        self.assertEqual(info["first_samples"], [0, 1, 0, 1])

    def test_stereo_channels_are_independent(self):
        # Left gets +1 steps, right always the "no change" nibble 0.  Because
        # IMA is differential the left channel climbs while the right stays at 0.
        info = parse(make_file(bytes([0x10] * 4), channels=2))
        self.assertEqual(info["first_samples"], [1, 0, 2, 0, 3, 0, 4, 0])

    def test_predictor_clamped(self):
        # Endless full-scale positive nibbles must saturate, never wrap.
        info = parse(make_file(b"\x77" * 4096))
        self.assertEqual(info["peak"], 32767)

    def test_negative_predictor_clamped(self):
        info = parse(make_file(b"\xff" * 4096))
        self.assertEqual(info["peak"], 32768)

    def test_nibble_zero_three_holds_predictor(self):
        # Nibble 8 (high bit set, magnitude 0) subtracts step>>3 from itself, so
        # a value of 0 stays 0 and the stream never leaves silence.
        info = parse(make_file(b"\x88" * 64))
        self.assertEqual(info["peak"], 0)

    def test_first_samples_capped_at_eight(self):
        info = parse(make_file(b"\x00\x00\x00\x00\x00"))
        self.assertEqual(len(info["first_samples"]), 8)

    def test_short_payload_first_samples(self):
        # One byte always yields two samples, one per nibble.
        info = parse(make_file(b"\x00"))
        self.assertEqual(info["samples"], 2)
        self.assertEqual(info["first_samples"], [0, 0])

    def test_empty_payload(self):
        info = parse(make_file(b""))
        self.assertEqual(info["channels"], 1)
        self.assertEqual(info["data_size"], 0)
        self.assertEqual(info["samples"], 0)
        self.assertEqual(info["duration"], 0.0)
        self.assertEqual(info["peak"], 0)
        self.assertEqual(info["first_samples"], [])
        self.assertEqual(info["crc32"], format(zlib.crc32(b"") & 0xFFFFFFFF, "08x"))

    def test_duration_rounding(self):
        # 48 stereo samples at 44100 Hz -> 24 frames.
        info = parse(make_file(b"\x00" * 48, sample_rate=44100, channels=2))
        self.assertEqual(info["samples"], 48)
        self.assertEqual(info["duration"], round(48 / 44100, 6))

    def test_extra_trailing_bytes_ignored(self):
        blob = make_file(b"\x00" * 4, data_size=4) + b"\xff" * 10
        info = parse(blob)
        self.assertEqual(info["data_size"], 4)
        self.assertEqual(info["samples"], 8)

    def test_high_sample_rate(self):
        info = parse(make_file(b"\x00" * 4, sample_rate=192000))
        self.assertEqual(info["sample_rate"], 192000)
        self.assertEqual(info["duration"], round(8 / 192000, 6))


class TestErrors(unittest.TestCase):
    def test_reject_invalid(self):
        with self.assertRaises(KvagError):
            parse(b"INVALID")

    def test_empty(self):
        with self.assertRaises(KvagError):
            parse(b"")

    def test_short_header(self):
        for length in range(4, 14):
            with self.assertRaises(KvagError):
                parse(b"KVAG" + b"\x00" * (length - 4))

    def test_bad_magic(self):
        with self.assertRaises(KvagError):
            parse(make_file(b"\x00" * 4, magic=b"JUNK"))
        with self.assertRaises(KvagError):
            parse(make_file(b"\x00" * 4, magic=b"kvag"))

    def test_zero_sample_rate(self):
        with self.assertRaises(KvagError):
            parse(make_file(b"\x00" * 4, sample_rate=0))

    def test_truncated_payload(self):
        with self.assertRaises(KvagError):
            parse(make_file(b"\x00" * 4, data_size=8))

    def test_missing_payload(self):
        with self.assertRaises(KvagError):
            parse(make_file(b"", data_size=1))

    def test_unsupported_channel_count(self):
        # The header stores channels-1, so 2 means three channels and 0xFFFF
        # means "zero channels".  Both are outside the mono/stereo range.
        for channels_minus_one in (2, 3, 0xFFFF):
            blob = b"KVAG" + struct.pack("<IIH", 4, 44100, channels_minus_one) + b"\x00" * 4
            with self.assertRaises(KvagError):
                parse(blob)

    def test_accepts_bytearray_and_memoryview(self):
        blob = make_file(b"\x00" * 4)
        self.assertEqual(parse(bytearray(blob)), parse(blob))
        self.assertEqual(parse(memoryview(blob)), parse(blob))


if __name__ == "__main__":
    unittest.main()
