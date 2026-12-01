import json
import re
import struct
import subprocess
import sys
import unittest
from pathlib import Path

from derfkit.derf import (
    DERF_SAMPLE_RATE,
    DERF_STEP_TABLE,
    DerfError,
    decode_derf_dpcm,
    parse,
)

ROOT = Path(__file__).resolve().parent.parent
EX_DIR = ROOT / "examples"

# Native FFmpeg AV_CODEC_ID_DERF_DPCM reference vectors for the shipped
# examples (verified against the libavcodec DERF decoder).
MONO_PAYLOAD = bytes.fromhex("05102235485590a8c4d20f1e2d3c8b9a40c050d0129238b8")
MONO_SAMPLES = [
    5, 22, 119, 717, 4377, 17012, 16995, 16822,
    14323, 4830, 4846, 4912, 5191, 6357, 6346, 6301,
    8008, 6301, 14146, 6301, 6322, 6301, 7097, 6301,
]
MONO_CRC32 = "0d791d18"

STEREO_PAYLOAD = bytes.fromhex(
    "20a034b446c652d28c0c9f1f"
    "ad2dbe3e5ada41c133b31999"
)
STEREO_SAMPLES = [
    80, -80, 624, -624, 3648, -3648, 13141, -13141,
    13129, -13129, 13056, -13056, 12777, -12777, 11366, -11366,
    31716, -31716, 32767, -32768, 32767, -32768, 32767, -32768,
]
STEREO_CRC32 = "cca5f77d"


def make_adp(channels=1, payload=b"", data_size=None, magic=b"DERF",
             header_channels=None, extra=b""):
    """Build a DERF container; ``data_size`` can lie to test truncation."""
    ds = len(payload) if data_size is None else data_size
    ch = channels if header_channels is None else header_channels
    return magic + struct.pack("<II", ch, ds) + payload + extra


class TestStepTable(unittest.TestCase):
    def test_table_shape_and_anchors(self):
        # The native table has exactly 96 int32 steps (indices 0..95).
        self.assertEqual(len(DERF_STEP_TABLE), 96)
        self.assertEqual(DERF_STEP_TABLE[0], 0)
        self.assertEqual(DERF_STEP_TABLE[1], 1)
        self.assertEqual(DERF_STEP_TABLE[14], 14)
        self.assertEqual(DERF_STEP_TABLE[15], 16)
        self.assertEqual(DERF_STEP_TABLE[40], 173)
        # Distinctive entries of the Xilam non-linear curve.
        self.assertEqual(
            DERF_STEP_TABLE[68:72], (2499, 2749, 3024, 3327)
        )
        self.assertEqual(DERF_STEP_TABLE[82], 9493)
        self.assertEqual(DERF_STEP_TABLE[85], 12635)
        self.assertEqual(DERF_STEP_TABLE[95], 32767)
        # Non-decreasing (non-linear companding curve).
        self.assertTrue(
            all(a <= b for a, b in zip(DERF_STEP_TABLE, DERF_STEP_TABLE[1:]))
        )

    def test_each_index_maps_to_table_step_with_sign_branch(self):
        for idx in range(96):
            # High bit clear -> positive delta, state starts at zero.
            self.assertEqual(
                decode_derf_dpcm(bytes([idx]), 1), [DERF_STEP_TABLE[idx]],
                msg="positive index %d" % idx,
            )
            # High bit set -> sign branch negates the same step.
            self.assertEqual(
                decode_derf_dpcm(bytes([0x80 | idx]), 1),
                [-DERF_STEP_TABLE[idx]],
                msg="negative index %d" % idx,
            )

    def test_out_of_range_low_seven_bit_index_clamps(self):
        # Indices 96..127 are beyond the 96-entry table and must clamp to
        # the final step (32767), not read out of bounds or wrap.
        for idx in range(96, 128):
            self.assertEqual(decode_derf_dpcm(bytes([idx]), 1), [32767])
            self.assertEqual(
                decode_derf_dpcm(bytes([0x80 | idx]), 1), [-32767]
            )

    def test_clamp_affects_running_state(self):
        # idx=127 clamps to step 32767; 5 + 32767 saturates to 32767.
        self.assertEqual(decode_derf_dpcm(b"\x05\x7f", 1), [5, 32767])


class TestSaturationAndExtremes(unittest.TestCase):
    def test_consecutive_positive_extremes_hold_at_max(self):
        self.assertEqual(
            decode_derf_dpcm(b"\x7f\x7f\x7f", 1),
            [32767, 32767, 32767],
        )

    def test_consecutive_negative_extremes_saturate_to_s16_min(self):
        self.assertEqual(
            decode_derf_dpcm(b"\xff\xff\xff", 1),
            [-32767, -32768, -32768],
        )

    def test_clip_matches_av_clip_int16(self):
        # A large positive run must never exceed 32767.
        out = decode_derf_dpcm(b"\x7f" * 8, 1)
        self.assertEqual(out, [32767] * 8)
        # A large negative run must reach exactly -32768 (not -32767).
        out = decode_derf_dpcm(b"\xff" * 8, 1)
        self.assertEqual(out[0], -32767)
        self.assertEqual(out[1:], [-32768] * 7)

    def test_peak_reports_absolute_s16_extreme(self):
        result = parse(make_adp(1, b"\xff\xff"))
        self.assertEqual(result["samples"], 2)
        self.assertEqual(result["peak"], 32768)
        self.assertEqual(result["first_samples"], [-32767, -32768])


class TestStereoIsolationAndInterleave(unittest.TestCase):
    def test_alternating_states_are_isolated(self):
        # Even bytes drive L (state 0), odd bytes drive R (state 1); the
        # channels accumulate independently and emit frame-interleaved.
        payload = bytes([0x05, 0x10, 0x22, 0x05])
        self.assertEqual(
            decode_derf_dpcm(payload, 2),
            [5, 17, 102, 22],
        )

    def test_one_channel_saturates_without_aliasing_other(self):
        payload = bytes([0x7F, 0x05, 0x7F, 0x05])
        self.assertEqual(
            decode_derf_dpcm(payload, 2),
            [32767, 5, 32767, 10],
        )

    def test_mirrored_stereo_pair(self):
        # Same index, opposite sign on the two interleaved channels.
        self.assertEqual(
            decode_derf_dpcm(bytes.fromhex("20a034b4"), 2),
            [80, -80, 624, -624],
        )

    def test_parse_stereo_container_summary(self):
        blob = make_adp(2, STEREO_PAYLOAD)
        result = parse(blob)
        self.assertEqual(result["channels"], 2)
        self.assertEqual(result["sample_rate"], DERF_SAMPLE_RATE)
        self.assertEqual(result["data_size"], 24)
        self.assertEqual(result["samples"], 12)  # data_size // channels
        self.assertEqual(result["duration"], round(12 / DERF_SAMPLE_RATE, 6))
        self.assertEqual(result["first_samples"], STEREO_SAMPLES[:8])
        self.assertEqual(result["crc32"], STEREO_CRC32)
        self.assertEqual(len(result["first_samples"]), 8)


class TestExampleFiles(unittest.TestCase):
    def test_examples_parse(self):
        files = sorted(EX_DIR.glob("*.adp"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertGreater(res["samples"], 0)
            self.assertRegex(res["crc32"], r"^[0-9a-f]{8}$")
            self.assertEqual(res["sample_rate"], 22050)

    def test_mono_example_golden(self):
        res = parse((EX_DIR / "derf_mono.adp").read_bytes())
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["data_size"], 24)
        self.assertEqual(res["samples"], 24)
        self.assertEqual(res["duration"], 0.001088)
        self.assertEqual(res["peak"], 17012)
        self.assertEqual(res["first_samples"], MONO_SAMPLES[:8])
        self.assertEqual(res["crc32"], MONO_CRC32)
        # Full decoded waveform regression against the native reference.
        self.assertEqual(
            decode_derf_dpcm(MONO_PAYLOAD, 1), MONO_SAMPLES
        )

    def test_stereo_example_golden(self):
        res = parse((EX_DIR / "derf_stereo.adp").read_bytes())
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["data_size"], 24)
        self.assertEqual(res["samples"], 12)
        self.assertEqual(res["duration"], 0.000544)
        self.assertEqual(res["peak"], 32768)
        self.assertEqual(res["first_samples"], STEREO_SAMPLES[:8])
        self.assertEqual(res["crc32"], STEREO_CRC32)
        # Full interleaved waveform + per-channel isolation regression.
        interleaved = decode_derf_dpcm(STEREO_PAYLOAD, 2)
        self.assertEqual(interleaved, STEREO_SAMPLES)
        left = interleaved[0::2]
        right = interleaved[1::2]
        # The shipped vector is a sign-mirrored L/R construction while the
        # signal stays in range; the final pairs hit the asymmetric int16
        # clip (+32767 vs -32768) and are pinned by STEREO_SAMPLES above.
        self.assertEqual(left[:9], [-s for s in right[:9]])
        self.assertEqual(left[-3:], [32767, 32767, 32767])
        self.assertEqual(right[-3:], [-32768, -32768, -32768])


class TestContainerValidation(unittest.TestCase):
    def test_reject_bad_magic(self):
        with self.assertRaises(DerfError):
            parse(b"BAD!" + b"\x00" * 12)
        with self.assertRaises(DerfError):
            parse(make_adp(1, b"\x00" * 4, magic=b"NOPE"))

    def test_reject_short_header_and_empty_input(self):
        for bad in (b"", b"DER", b"DERF", b"DERF\x00\x00\x00"):
            with self.assertRaises(DerfError):
                parse(bad)

    def test_reject_unsupported_channel_counts(self):
        for channels in (0, 3, 4, 255):
            with self.assertRaises(DerfError):
                parse(make_adp(channels, b""))

    def test_reject_odd_stereo_payload(self):
        # Exactly 3 payload bytes declared for stereo: odd length is illegal.
        with self.assertRaises(DerfError):
            parse(make_adp(2, b"\x00\x00\x00"))
        # Even length is accepted (empty-ish one sample pair).
        res = parse(make_adp(2, b"\x05\x05"))
        self.assertEqual(res["samples"], 1)

    def test_reject_truncated_payload(self):
        # Header declares 24 payload bytes but only 4 are present.
        blob = make_adp(1, b"\x05" * 4, data_size=24)
        self.assertEqual(len(blob), 16)
        with self.assertRaises(DerfError):
            parse(blob)
        # Huge declared size must not crash or over-read.
        with self.assertRaises(DerfError):
            parse(make_adp(1, b"\x05", data_size=0xFFFFFFFF))

    def test_reject_trailing_bytes(self):
        blob = make_adp(1, MONO_PAYLOAD, extra=b"\x00")
        with self.assertRaises(DerfError):
            parse(blob)
        blob_stereo = make_adp(2, STEREO_PAYLOAD, extra=b"\xde\xad")
        with self.assertRaises(DerfError):
            parse(blob_stereo)

    def test_empty_stream_contract(self):
        for channels in (1, 2):
            res = parse(make_adp(channels, b""))
            self.assertEqual(res["channels"], channels)
            self.assertEqual(res["data_size"], 0)
            self.assertEqual(res["samples"], 0)
            self.assertEqual(res["duration"], 0.0)
            self.assertEqual(res["peak"], 0)
            self.assertEqual(res["first_samples"], [])
            self.assertEqual(res["crc32"], "00000000")

    def test_empty_declaration_with_trailing_byte_is_rejected(self):
        with self.assertRaises(DerfError):
            parse(make_adp(1, b"", extra=b"\x00"))

    def test_accept_bytearray(self):
        res = parse(bytearray(make_adp(1, b"\x05")))
        self.assertEqual(res["first_samples"], [5])

    def test_reject_non_bytes(self):
        for bad in ("DERF", None, 12345):
            with self.assertRaises(DerfError):
                parse(bad)


class TestDerfinfoCli(unittest.TestCase):
    def test_cli_reports_examples_as_json(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "derfinfo.py"),
             str(EX_DIR / "derf_mono.adp"),
             str(EX_DIR / "derf_stereo.adp")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        by_file = {Path(item["file"]).name: item for item in report}
        self.assertEqual(by_file["derf_mono.adp"]["crc32"], MONO_CRC32)
        self.assertEqual(by_file["derf_stereo.adp"]["crc32"], STEREO_CRC32)
        self.assertNotIn("error", by_file["derf_mono.adp"])

    def test_cli_records_malformed_file_without_crashing(self):
        bad = ROOT / "tests" / "_tmp_bad.adp"
        bad.write_bytes(b"BAD!" + b"\x00" * 12)
        try:
            proc = subprocess.run(
                [sys.executable, str(ROOT / "derfinfo.py"), str(bad)],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertIn("error", report[0])
        finally:
            bad.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
