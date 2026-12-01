import struct
import unittest
import zlib
from pathlib import Path

from cbd2kit.cbd2 import DELTA_TABLE, Cbd2Error, parse


def build(sample_rate=22050, channels=1, packets=(), reserved=0):
    header = b"CBD2DPCM" + struct.pack("<HBBI", sample_rate, channels, reserved, len(packets))
    body = b"".join(struct.pack("<I", len(p)) + p for p in packets)
    return header + body


def code(n):
    return n + 128


def tab(n):
    return DELTA_TABLE[n + 128]


def sat16(v):
    return max(-32768, min(32767, v))


ZERO_PCM = b"\x00" * 4
ZERO_PCM_CRC = format(zlib.crc32(ZERO_PCM), "08x")


class TestCbd2(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.cbd2"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertGreater(res["sample_rate"], 0)
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(Cbd2Error):
            parse(b"BADCBD2!" + b"\x00" * 16)

    def test_delta_table_truncates_toward_zero(self):
        # C-style truncation, not Python floor division: negative non-multiples
        # of 32 must be rounded toward zero.
        for n in range(-128, 128):
            expected = int(n ** 3 / 32)  # truncation toward zero
            self.assertEqual(DELTA_TABLE[n + 128], expected)
        self.assertEqual(tab(-2), 0)
        self.assertEqual(tab(-3), 0)
        self.assertEqual(tab(-4), -2)

    def test_absolute_code_replaces_predictor(self):
        # Odd code n=-5 -> absolute table value, regardless of prior state.
        res = parse(build(packets=(bytes([code(-5)]),)))
        self.assertEqual(res["first_samples"], [tab(-5)])
        self.assertEqual(res["peak"], abs(tab(-5)))

    def test_delta_code_accumulates(self):
        res = parse(build(packets=(bytes([code(4), code(-6)]),)))
        expected = [tab(4), sat16(tab(4) + tab(-6))]
        self.assertEqual(res["first_samples"], expected)

    def test_saturation_clamps_instead_of_wrapping(self):
        # Even codes whose accumulated delta overflows int16 must clamp, not wrap.
        res = parse(build(packets=(bytes([code(100), code(100)]),)))
        self.assertEqual(res["first_samples"][1], 32767)
        res = parse(build(packets=(bytes([code(-100), code(-100)]),)))
        self.assertEqual(res["first_samples"][1], -32768)
        self.assertEqual(res["peak"], 32768)

    def test_absolute_code_saturates_large_table_entries(self):
        res = parse(build(packets=(bytes([code(127)]),)))
        self.assertEqual(res["first_samples"], [32767])
        res = parse(build(packets=(bytes([code(-128)]),)))
        self.assertEqual(res["first_samples"], [-32768])

    def test_stereo_interleaving_and_independent_state(self):
        # Even delta codes: L and R predictors evolve independently.
        res = parse(build(channels=2, packets=(bytes([code(4), code(6), code(-2), code(-4)]),)))
        expected = [tab(4), tab(6), sat16(tab(4) + tab(-2)), sat16(tab(6) + tab(-4))]
        self.assertEqual(res["first_samples"], expected)
        self.assertEqual(res["samples"], 2)

    def test_predictor_state_persists_across_packets(self):
        first = bytes([code(4)])
        second = bytes([code(6)])
        res = parse(build(packets=(first, second)))
        self.assertEqual(res["packets"], 2)
        self.assertEqual(res["first_samples"], [tab(4), sat16(tab(4) + tab(6))])

    def test_stereo_state_persists_across_even_packets(self):
        p1 = bytes([code(4), code(6)])
        p2 = bytes([code(-2), code(-4)])
        res = parse(build(channels=2, packets=(p1, p2)))
        expected = [tab(4), tab(6), sat16(tab(4) + tab(-2)), sat16(tab(6) + tab(-4))]
        self.assertEqual(res["first_samples"], expected)

    def test_output_fields_align_with_readme(self):
        payload = bytes([code(2), code(-3)])
        data = build(sample_rate=8000, channels=1, packets=(payload,))
        res = parse(data)
        self.assertEqual(
            set(res),
            {"channels", "sample_rate", "packets", "samples", "duration",
             "peak", "first_samples", "crc32"},
        )
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["sample_rate"], 8000)
        self.assertEqual(res["packets"], 1)
        self.assertEqual(res["samples"], 2)
        self.assertEqual(res["duration"], round(2 / 8000, 6))
        self.assertEqual(res["first_samples"], [0, 0])
        self.assertEqual(res["crc32"], ZERO_PCM_CRC)
        self.assertRegex(res["crc32"], r"^[0-9a-f]{8}$")

    def test_empty_stream_is_valid(self):
        res = parse(build(packets=()))
        self.assertEqual(res["packets"], 0)
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["crc32"], "00000000")
        self.assertEqual(res["duration"], 0.0)

    def test_reject_zero_sample_rate(self):
        with self.assertRaises(Cbd2Error):
            parse(build(sample_rate=0, packets=(bytes([code(1)]),)))

    def test_reject_unsupported_channels(self):
        with self.assertRaises(Cbd2Error):
            parse(build(channels=3, packets=(bytes([code(1)]),)))

    def test_reject_nonzero_reserved(self):
        with self.assertRaises(Cbd2Error):
            parse(build(reserved=1, packets=(bytes([code(1)]),)))

    def test_reject_empty_packet(self):
        with self.assertRaises(Cbd2Error):
            parse(build(packets=(b"",)))

    def test_reject_odd_stereo_packet(self):
        with self.assertRaises(Cbd2Error):
            parse(build(channels=2, packets=(bytes([code(1), code(2), code(3)]),)))

    def test_reject_truncated_length_prefix(self):
        data = build(packets=(bytes([code(1)]),))[:-2]
        with self.assertRaises(Cbd2Error):
            parse(data)

    def test_reject_truncated_payload(self):
        data = build(packets=(bytes([code(1), code(2)]),))[:-1]
        with self.assertRaises(Cbd2Error):
            parse(data)

    def test_reject_trailing_bytes(self):
        data = build(packets=(bytes([code(1)]),)) + b"\x00"
        with self.assertRaises(Cbd2Error):
            parse(data)

    def test_reject_non_bytes_input(self):
        with self.assertRaises(Cbd2Error):
            parse("not bytes")


if __name__ == "__main__":
    unittest.main()
