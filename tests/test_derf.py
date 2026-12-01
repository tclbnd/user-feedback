import struct
import unittest
from pathlib import Path

from derfkit.derf import DERF_STEP_TABLE, DerfError, parse


def make_derf(channels: int, payload: bytes, data_size: int = None) -> bytes:
    if data_size is None:
        data_size = len(payload)
    return b"DERF" + struct.pack("<II", channels, data_size) + payload


class TestDerf(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.adp"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_examples_shape(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        mono = parse((ex_dir / "derf_mono.adp").read_bytes())
        stereo = parse((ex_dir / "derf_stereo.adp").read_bytes())
        self.assertEqual(mono["channels"], 1)
        self.assertEqual(mono["sample_rate"], 22050)
        self.assertEqual(mono["data_size"], 24)
        self.assertEqual(mono["samples"], 24)
        self.assertEqual(stereo["channels"], 2)
        self.assertEqual(stereo["data_size"], 24)
        self.assertEqual(stereo["samples"], 12)
        self.assertEqual(len(stereo["first_samples"]), 8)
        # golden regression values for the shipped examples
        self.assertEqual(mono["first_samples"],
                         [-20, -84, -220, -432, -848, -1316, -1252, -1092])
        self.assertEqual(mono["peak"], 1316)
        self.assertEqual(mono["crc32"], "e1878903")
        self.assertEqual(stereo["first_samples"],
                         [-128, 128, -336, 336, -744, 744, -1200, 1200])
        self.assertEqual(stereo["peak"], 1780)
        self.assertEqual(stereo["crc32"], "3b8c3577")

    def test_step_table_segments(self):
        self.assertEqual(len(DERF_STEP_TABLE), 128)
        self.assertEqual(DERF_STEP_TABLE[0], 0)
        self.assertEqual(DERF_STEP_TABLE[1], 4)
        self.assertEqual(DERF_STEP_TABLE[63], 252)
        self.assertEqual(DERF_STEP_TABLE[64], 384)
        self.assertEqual(DERF_STEP_TABLE[95], 508)
        self.assertEqual(DERF_STEP_TABLE[96], 640)
        self.assertEqual(DERF_STEP_TABLE[127], 764)

    def test_sign_bit_branch(self):
        res = parse(make_derf(1, bytes([0x81, 0x01, 0x7F, 0xFF])))
        self.assertEqual(res["first_samples"], [4, 0, -764, 0])
        self.assertEqual(res["peak"], 764)

    def test_high_index_steps(self):
        res = parse(make_derf(1, bytes([0x3F, 0xC0, 0xDF, 0xE0, 0xFF])))
        # -252, +384, +508, +640, +764 cumulative
        self.assertEqual(
            res["first_samples"], [-252, 132, 640, 1280, 2044]
        )

    def test_saturation_positive(self):
        res = parse(make_derf(1, bytes([0xFF] * 50)))
        pcm = res["first_samples"]
        self.assertEqual(pcm[0], 764)
        self.assertEqual(res["peak"], 32767)
        # 764 * 42 = 32088, next step saturates and stays pinned
        res2 = parse(make_derf(1, bytes([0xFF] * 43)))
        self.assertEqual(res2["peak"], 32767)

    def test_saturation_negative(self):
        res = parse(make_derf(1, bytes([0x7F] * 50)))
        self.assertEqual(res["peak"], 32768)

    def test_stereo_state_isolation_and_interleave(self):
        res = parse(make_derf(2, bytes([0x81, 0x01, 0x81, 0x01])))
        self.assertEqual(res["samples"], 2)
        self.assertEqual(res["first_samples"], [4, -4, 8, -8])

    def test_stereo_channels_do_not_alias(self):
        # left climbs, right stays at zero
        payload = bytes([0x81, 0x00] * 4)
        res = parse(make_derf(2, payload))
        self.assertEqual(res["first_samples"], [4, 0, 8, 0, 12, 0, 16, 0])

    def test_empty_stream(self):
        res = parse(make_derf(1, b""))
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["duration"], 0.0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["crc32"], "00000000")

    def test_reject_bad_magic(self):
        with self.assertRaises(DerfError):
            parse(b"BAD!" + b"\x00" * 12)

    def test_reject_short_header(self):
        for blob in (b"", b"DERF", b"DERF" + b"\x00" * 7):
            with self.assertRaises(DerfError):
                parse(blob)

    def test_reject_non_bytes(self):
        with self.assertRaises(DerfError):
            parse("DERF")

    def test_reject_bad_channels(self):
        for channels in (0, 3, 17, 0xFFFFFFFF):
            with self.assertRaises(DerfError):
                parse(make_derf(channels, b"\x00" * 4))

    def test_reject_odd_stereo_payload(self):
        with self.assertRaises(DerfError):
            parse(make_derf(2, b"\x00" * 3))

    def test_reject_truncated_payload(self):
        blob = make_derf(1, b"\x00" * 4, data_size=8)
        with self.assertRaises(DerfError):
            parse(blob)

    def test_reject_trailing_bytes(self):
        blob = make_derf(1, b"\x00" * 4) + b"\x00"
        with self.assertRaises(DerfError):
            parse(blob)

    def test_bytearray_and_memoryview_accepted(self):
        blob = make_derf(1, bytes([0x81]))
        self.assertEqual(parse(bytearray(blob))["first_samples"], [4])
        self.assertEqual(parse(memoryview(blob))["first_samples"], [4])


if __name__ == "__main__":
    unittest.main()
