import struct
import unittest
import zlib
from pathlib import Path

from qoakit.qoa import (
    DEQUANT,
    QOA_MAGIC,
    QoaError,
    _clamp_int16,
    _lms_predict,
    _lms_update,
    parse,
)

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def build_frame(channels, sample_rate, frame_samples, lms_states, slice_words):
    """Assemble a valid QOA frame from LMS states and 64-bit slice words."""
    num_slices = (frame_samples + 19) // 20
    frame_size = 8 + 16 * channels + 8 * num_slices * channels
    header = (
        (channels & 0xFF) << 56
        | (sample_rate & 0xFFFFFF) << 32
        | (frame_samples & 0xFFFF) << 16
        | (frame_size & 0xFFFF)
    )
    parts = [struct.pack(">Q", header)]
    for history, weights in lms_states:
        parts.append(struct.pack(">4h", *history))
        parts.append(struct.pack(">4h", *weights))
    for word in slice_words:
        parts.append(struct.pack(">Q", word))
    return b"".join(parts)


def build_file(total_samples, frames):
    return QOA_MAGIC + struct.pack(">I", total_samples) + b"".join(frames)


def slice_word(scale_factor, residuals):
    word = scale_factor & 0xF
    for q in residuals:
        word = (word << 3) | (q & 0x7)
    return word


def zero_state(channels):
    return [([0, 0, 0, 0], [0, 0, 0, 0]) for _ in range(channels)]


class TestQoaExamples(unittest.TestCase):
    def test_examples_parse(self):
        files = sorted(EXAMPLES.glob("*.qoa"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertGreater(res["channels"], 0)
            self.assertGreater(res["sample_rate"], 0)
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)
            self.assertEqual(len(res["first_samples"]), 8)
            self.assertGreater(res["peak"], 0)
            self.assertEqual(res["frames"], 1)

    def test_mono_example_known_digest(self):
        res = parse((EXAMPLES / "qoa_mono.qoa").read_bytes())
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["sample_rate"], 44100)
        self.assertEqual(res["samples"], 40)
        self.assertEqual(res["duration"], round(40 / 44100, 6))
        self.assertEqual(
            res["first_samples"], [-948, -650, -562, -190, -125, 552, 563, 676]
        )
        self.assertEqual(res["peak"], 5704)
        self.assertEqual(res["crc32"], "1b142058")

    def test_stereo_example_known_digest(self):
        res = parse((EXAMPLES / "qoa_stereo.qoa").read_bytes())
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["sample_rate"], 48000)
        self.assertEqual(res["samples"], 40)
        self.assertEqual(
            res["first_samples"], [-371, 903, -469, -826, -632, -279, 566, -1086]
        )
        self.assertEqual(res["peak"], 5721)
        self.assertEqual(res["crc32"], "510634a2")

    def test_first_samples_serialise_as_little_endian_int16(self):
        res = parse((EXAMPLES / "qoa_stereo.qoa").read_bytes())
        head = struct.pack("<8h", *res["first_samples"])
        # Every sample round-trips through signed little-endian int16.
        self.assertEqual(struct.unpack("<8h", head), tuple(res["first_samples"]))
        self.assertRegex(res["crc32"], r"[0-9a-f]{8}")


class TestLmsPrimitives(unittest.TestCase):
    def test_predict_uses_four_tap_dot_product(self):
        history = [120, -180, 64, -16]
        weights = [-4096, 8192, -3072, 2048]
        dot = sum(h * w for h, w in zip(history, weights))
        self.assertEqual(_lms_predict(history, weights), dot >> 13)

    def test_predict_clamps_to_int16(self):
        history = [32767, 32767, 32767, 32767]
        weights = [32767, 32767, 32767, 32767]
        self.assertEqual(_lms_predict(history, weights), 32767)
        history = [-32768] * 4
        weights = [32767] * 4
        self.assertEqual(_lms_predict(history, weights), -32768)

    def test_update_rotates_history_and_adapts_weights(self):
        history = [10, -20, 30, -40]
        weights = [100, -100, 200, -200]
        _lms_update(history, weights, 160)
        self.assertEqual(history, [-20, 30, -40, 160])
        delta = 160 >> 4  # 10; sign follows each history sample
        self.assertEqual(weights, [110, -110, 210, -210])
        # After the first update history is [-20, 30, -40, 160]; a negative
        # sample makes delta negative, and each negative history flips its sign.
        _lms_update(history, weights, -160)
        # delta2 = -10; history[0] = -20 -> adjustment = +10
        self.assertEqual(weights[0], 120)
        self.assertEqual(history[3], -160)

    def test_update_clamps_weights_to_int16(self):
        history = [1, 1, 1, 1]
        weights = [32760, 32760, 32760, 32760]
        _lms_update(history, weights, 32767)
        self.assertEqual(weights, [32767, 32767, 32767, 32767])
        history = [1, 1, 1, 1]
        weights = [-32760, -32760, -32760, -32760]
        _lms_update(history, weights, -32768)
        self.assertEqual(weights, [-32768, -32768, -32768, -32768])

    def test_clamp_helper(self):
        self.assertEqual(_clamp_int16(0), 0)
        self.assertEqual(_clamp_int16(40000), 32767)
        self.assertEqual(_clamp_int16(-40000), -32768)


class TestStreamDecoding(unittest.TestCase):
    def test_zero_lms_state_decodes_raw_residuals(self):
        # All residuals index 0 -> DEQUANT[sf][0]; with zero state the first
        # prediction is zero, so the first sample equals the residual itself.
        word = slice_word(0, [4] + [0] * 19)  # first residual +5
        frame = build_frame(1, 44100, 20, zero_state(1), [word])
        res = parse(build_file(20, [frame]))
        self.assertEqual(res["first_samples"][0], DEQUANT[0][4])

    def test_zero_state_unit_residuals_keep_predictor_frozen(self):
        # Residual +1 every step keeps delta = sample >> 4 at zero, so weights
        # never adapt and every one of the 20 samples stays exactly 1.
        word = slice_word(0, [0] * 20)
        frame = build_frame(1, 44100, 20, zero_state(1), [word])
        res = parse(build_file(20, [frame]))
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["samples"], 20)
        self.assertEqual(res["first_samples"], [1] * 8)
        self.assertEqual(res["peak"], 1)

    def test_lms_adaptation_on_real_slice(self):
        # First frame of examples/qoa_mono.qoa with its on-disk LMS state and
        # the two 64-bit slices; hand-checked first prediction is -360 and the
        # scale-4/index-7 residual is -588, giving sample -948.
        frame = build_frame(
            1,
            44100,
            40,
            [([120, -240, 360, -180], [0, 0, -4096, 8192])],
            [
                0x4EA878CEA878CEA8,
                0x7C67543C67543C67,
            ],
        )
        data = build_file(40, [frame])
        res = parse(data)
        self.assertEqual(
            res["first_samples"], [-948, -650, -562, -190, -125, 552, 563, 676]
        )

    def test_sample_clamps_at_int16_bounds(self):
        # 32767*32767 >> 13 = 131071, clamped to 32767; +14336 stays clamped.
        state = [([32767, 0, 0, 0], [32767, 0, 0, 0])]
        word = slice_word(15, [6] + [0] * 19)  # residual +14336
        frame = build_frame(1, 8000, 20, state, [word])
        res = parse(build_file(20, [frame]))
        self.assertEqual(res["first_samples"][0], 32767)
        self.assertEqual(res["peak"], 32767)

        state = [([-32768, 0, 0, 0], [32767, 0, 0, 0])]
        word = slice_word(15, [7] + [0] * 19)  # residual -14336
        frame = build_frame(1, 8000, 20, state, [word])
        res = parse(build_file(20, [frame]))
        self.assertEqual(res["first_samples"][0], -32768)
        self.assertEqual(res["peak"], 32768)

    def test_stereo_slices_are_channel_interleaved(self):
        states = zero_state(2)
        # ch0 first slice: q 0,2,... -> first samples 1, 3
        word_l = slice_word(0, [0, 2] + [0] * 18)
        # ch1 first slice: q 4,1,... -> first samples 5, -1
        word_r = slice_word(0, [4, 1] + [0] * 18)
        frame = build_frame(2, 48000, 20, states, [word_l, word_r])
        res = parse(build_file(20, [frame]))
        self.assertEqual(res["channels"], 2)
        # interleaved L,R,L,R,...
        self.assertEqual(res["first_samples"][:4], [1, 5, 3, -1])
        self.assertEqual(res["samples"], 20)

    def test_partial_final_slice_only_keeps_fsamples_samples(self):
        # 21 samples -> 2 slices; only one sample is valid in the last slice.
        words = [slice_word(0, [0] * 20), slice_word(0, [2] + [0] * 19)]
        frame = build_frame(1, 8000, 21, zero_state(1), words)
        self.assertEqual(len(frame), 8 + 16 + 16)  # header + lms + 2 slices
        res = parse(build_file(21, [frame]))
        self.assertEqual(res["samples"], 21)
        self.assertEqual(res["peak"], 3)  # the 21st decoded sample

    def test_multiple_frames_concatenate_and_reset_lms_per_frame(self):
        word = slice_word(0, [0, 1] + [0] * 18)
        f1 = build_frame(1, 44100, 20, zero_state(1), [word])
        f2 = build_frame(1, 44100, 20, zero_state(1), [word])
        res = parse(build_file(40, [f1, f2]))
        self.assertEqual(res["frames"], 2)
        self.assertEqual(res["samples"], 40)
        # each frame starts from its own zeroed LMS state
        self.assertEqual(res["first_samples"][:2], [1, -1])
        self.assertEqual(res["first_samples"][0], 1)

    def test_multiframe_crc32_covers_all_concatenated_frames(self):
        # Unit residual (q=0) keeps the predictor frozen at sample value 1,
        # so 3 frames x 20 samples produce 60 interleaved int16 samples of 1.
        word = slice_word(0, [0] * 20)
        frames = [
            build_frame(1, 44100, 20, zero_state(1), [word]) for _ in range(3)
        ]
        res = parse(build_file(60, frames))
        expected_pcm = struct.pack("<60h", *([1] * 60))
        self.assertEqual(res["samples"], 60)
        self.assertEqual(res["peak"], 1)
        self.assertEqual(
            res["crc32"], "%08x" % (zlib.crc32(expected_pcm) & 0xFFFFFFFF)
        )


class TestErrorPaths(unittest.TestCase):
    def test_reject_invalid_magic(self):
        with self.assertRaises(QoaError):
            parse(b"NOPE" + b"\x00" * 24)

    def test_reject_non_bytes_input(self):
        with self.assertRaises(QoaError):
            parse("qoaf-not-bytes")
        with self.assertRaises(QoaError):
            parse(12345)

    def test_reject_bytearray_is_accepted(self):
        data = (EXAMPLES / "qoa_mono.qoa").read_bytes()
        res = parse(bytearray(data))
        self.assertEqual(res["samples"], 40)

    def test_reject_zero_total_samples(self):
        data = QOA_MAGIC + struct.pack(">I", 0) + b"\x00" * 8
        with self.assertRaises(QoaError):
            parse(data)

    def test_reject_truncated_file_header(self):
        with self.assertRaises(QoaError):
            parse(b"qoaf\x00\x00")

    def test_reject_truncated_frame_header(self):
        frame = build_frame(1, 44100, 20, zero_state(1), [0])
        good = build_file(20, [frame])
        for cut in (9, 12, 15):
            with self.assertRaises(QoaError):
                parse(good[:cut])

    def test_reject_truncated_lms_state_and_slices(self):
        frame = build_frame(1, 44100, 20, zero_state(1), [0])
        good = build_file(20, [frame])
        for cut in (20, 24, 30, 31):
            with self.assertRaises(QoaError):
                parse(good[:cut])

    def test_reject_invalid_channel_count(self):
        frame = build_frame(1, 44100, 20, zero_state(1), [0])
        bad = bytearray(frame)
        bad[0] = 0  # channels = 0
        with self.assertRaises(QoaError):
            parse(build_file(20, [bytes(bad)]))
        bad[0] = 9  # channels > 8
        with self.assertRaises(QoaError):
            parse(build_file(20, [bytes(bad)]))

    def test_reject_zero_sample_rate(self):
        frame = build_frame(1, 44100, 20, zero_state(1), [0])
        bad = bytearray(frame)
        bad[1] = bad[2] = bad[3] = 0
        with self.assertRaises(QoaError):
            parse(build_file(20, [bytes(bad)]))

    def test_reject_invalid_frame_samples(self):
        frame = build_frame(1, 44100, 20, zero_state(1), [0])
        bad = bytearray(frame)
        bad[4] = bad[5] = 0  # fsamples = 0
        with self.assertRaises(QoaError):
            parse(build_file(20, [bytes(bad)]))

    def test_reject_declared_frame_size_mismatch(self):
        frame = bytearray(build_frame(1, 44100, 20, zero_state(1), [0]))
        # Tamper with declared fsize (low two header bytes) while keeping payload.
        declared = struct.unpack(">H", frame[6:8])[0]
        frame[6:8] = struct.pack(">H", declared + 8)
        with self.assertRaises(QoaError):
            parse(build_file(20, [bytes(frame)]))

    def test_reject_zero_frame_size(self):
        frame = bytearray(build_frame(1, 44100, 20, zero_state(1), [0]))
        frame[6:8] = b"\x00\x00"
        with self.assertRaises(QoaError):
            parse(build_file(20, [bytes(frame)]))

    def test_reject_channel_count_change_between_frames(self):
        f1 = build_frame(1, 44100, 20, zero_state(1), [0])
        f2 = build_frame(2, 44100, 20, zero_state(2), [0, 0])
        with self.assertRaises(QoaError):
            parse(build_file(40, [f1, f2]))

    def test_reject_sample_rate_change_between_frames(self):
        f1 = build_frame(1, 44100, 20, zero_state(1), [0])
        f2 = build_frame(1, 48000, 20, zero_state(1), [0])
        with self.assertRaises(QoaError):
            parse(build_file(40, [f1, f2]))

    def test_reject_total_samples_mismatch(self):
        frame = build_frame(1, 44100, 20, zero_state(1), [0])
        with self.assertRaises(QoaError):
            parse(build_file(19, [frame]))
        with self.assertRaises(QoaError):
            parse(build_file(21, [frame]))

    def test_reject_trailing_bytes(self):
        frame = build_frame(1, 44100, 20, zero_state(1), [0])
        with self.assertRaises(QoaError):
            parse(build_file(20, [frame]) + b"\x00")

    def test_reject_stream_without_frames(self):
        with self.assertRaises(QoaError):
            parse(QOA_MAGIC + struct.pack(">I", 20))


if __name__ == "__main__":
    unittest.main()
