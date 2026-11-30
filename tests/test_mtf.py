import struct
import unittest
import zlib
from pathlib import Path

from mtfkit.mtf import MtfError, parse

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"

# Independent reference implementation written straight from the
# AV_CODEC_ID_ADPCM_IMA_MTF rules in FFmpeg libavcodec/adpcm.c, kept separate
# from the production code so tests do not merely re-use the same routines.
_STEP = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31,
    34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143,
    157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544,
    598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878,
    2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894,
    6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818,
    18500, 20350, 22385, 24623, 27086, 29794, 32767,
)
_INDEX = (-1, -1, -1, -1, 2, 4, 6, 8) * 2


def _ref_nibble(nibble, predictor, step_index):
    step = _STEP[step_index]
    diff = step >> 3
    if nibble & 4:
        diff += step
    if nibble & 2:
        diff += step >> 1
    if nibble & 1:
        diff += step >> 2
    predictor = predictor - diff if (nibble & 8) else predictor + diff
    predictor = max(-32768, min(32767, predictor))
    step_index = max(0, min(88, step_index + _INDEX[nibble]))
    return predictor, step_index


def reference_decode(packets, channels):
    """Decode raw MTF packets with continuously retained channel state."""
    predictor = [0] * channels
    step_index = [0] * channels
    out = []
    for pkt in packets:
        if channels == 1:
            for byte in pkt:  # high nibble first
                predictor[0], step_index[0] = _ref_nibble(
                    byte >> 4, predictor[0], step_index[0])
                out.append(predictor[0])
                predictor[0], step_index[0] = _ref_nibble(
                    byte & 0x0F, predictor[0], step_index[0])
                out.append(predictor[0])
        else:
            for i in range(0, len(pkt), 2):  # whole byte per channel
                left, right = pkt[i], pkt[i + 1]
                for nibble in (left >> 4, left & 0x0F):
                    predictor[0], step_index[0] = _ref_nibble(
                        nibble, predictor[0], step_index[0])
                    out.append(predictor[0])
                for nibble in (right >> 4, right & 0x0F):
                    predictor[1], step_index[1] = _ref_nibble(
                        nibble, predictor[1], step_index[1])
                    out.append(predictor[1])
    return out


def build_container(sample_rate, channels, packets, flags=0):
    header = b"MTFADPCM" + struct.pack(
        "<HBBI", sample_rate, channels, flags, len(packets))
    body = b"".join(struct.pack("<I", len(p)) + p for p in packets)
    return header + body


class TestMonoDecoding(unittest.TestCase):
    # Same payload as examples/mtf_mono.mtfa.
    MONO_PKT = bytes([
        0xFE, 0xDC, 0xBA, 0x98, 0x76, 0x54, 0x32, 0x10,
        0x0F, 0xE1, 0xD2, 0x78, 0x87, 0xF0,
    ])

    def test_examples_parse(self):
        files = sorted(EXAMPLES.glob("*.mtfa"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_matches_reference(self):
        data = build_container(44100, 1, [self.MONO_PKT])
        expected = reference_decode([self.MONO_PKT], 1)
        res = parse(data)
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["sample_rate"], 44100)
        self.assertEqual(res["packets"], 1)
        self.assertEqual(res["samples"], len(expected))
        self.assertEqual(res["first_samples"], expected[:8])
        self.assertEqual(res["peak"], max(abs(s) for s in expected))
        packed = struct.pack(f"<{len(expected)}h", *expected)
        self.assertEqual(res["crc32"], f"{zlib.crc32(packed) & 0xFFFFFFFF:08x}")
        self.assertEqual(res["duration"], round(len(expected) / 44100, 6))

    def test_high_nibble_first(self):
        # The first eight bytes enumerate nibbles 15..0 as high nibbles.
        data = build_container(8000, 1, [self.MONO_PKT[:8]])
        res = parse(data)
        ordered_nibbles = []
        for byte in self.MONO_PKT[:8]:
            ordered_nibbles.extend((byte >> 4, byte & 0x0F))
        self.assertEqual(ordered_nibbles, list(range(15, -1, -1)))
        expected = reference_decode([self.MONO_PKT[:8]], 1)
        self.assertEqual(res["first_samples"], expected[:8])

    def test_silence_packet(self):
        # Nibble 0 with zeroed state keeps the predictor at zero.
        res = parse(build_container(8000, 1, [b"\x00\x00"]))
        self.assertEqual(res["samples"], 4)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [0, 0, 0, 0])

    def test_state_persists_across_packets(self):
        p1 = bytes([0x73, 0x9A])
        p2 = bytes([0x21, 0xCC])
        split = parse(build_container(8000, 1, [p1, p2]))
        joined = parse(build_container(8000, 1, [p1 + p2]))
        self.assertEqual(split["samples"], joined["samples"])
        self.assertEqual(split["crc32"], joined["crc32"])
        self.assertEqual(split["first_samples"], joined["first_samples"])
        # Explicit expected sequence from the reference state machine.
        self.assertEqual(
            split["first_samples"], [11, 25, 21, 14, 21, 24, 13, 0])

    def test_empty_packet_keeps_state(self):
        p1 = bytes([0x73, 0x9A])
        with_empty = parse(build_container(8000, 1, [b"", p1]))
        without = parse(build_container(8000, 1, [p1]))
        self.assertEqual(with_empty["packets"], 2)
        self.assertEqual(with_empty["samples"], without["samples"])
        self.assertEqual(with_empty["crc32"], without["crc32"])

    def test_clip_and_index_clamp(self):
        # Saturated negative nibbles drive the predictor to the s16 floor and
        # the step index to its 88 ceiling without raising.
        pkt = b"\xff" * 40
        res = parse(build_container(8000, 1, [pkt]))
        self.assertEqual(res["peak"], 32768)
        self.assertEqual(res["samples"], 80)


class TestStereoDecoding(unittest.TestCase):
    # Same payload as examples/mtf_stereo.mtfa.
    STEREO_PKT = bytes([
        0xFE, 0x01, 0xDC, 0x23, 0x78, 0x87, 0xFF, 0x00,
        0x5A, 0xA5, 0xE2, 0x1D,
    ])

    def test_matches_reference(self):
        data = build_container(48000, 2, [self.STEREO_PKT])
        expected = reference_decode([self.STEREO_PKT], 2)
        res = parse(data)
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["samples"], len(expected) // 2)
        self.assertEqual(res["first_samples"], expected[:8])
        packed = struct.pack(f"<{len(expected)}h", *expected)
        self.assertEqual(res["crc32"], f"{zlib.crc32(packed) & 0xFFFFFFFF:08x}")

    def test_channel_mapping_byte_per_channel(self):
        # Even byte 0xFE belongs fully to the left channel, odd byte 0x01
        # fully to the right channel; each pair emits [L, L, R, R].
        res = parse(build_container(48000, 2, [bytes([0xFE, 0x01])]))
        expected = reference_decode([bytes([0xFE, 0x01])], 2)
        self.assertEqual(res["first_samples"], expected)
        self.assertEqual(expected, [-11, -37, 0, 1])
        # Left-channel samples must differ from right-channel samples here,
        # proving the bytes were not split across channels.
        self.assertEqual(expected[0:2], [-11, -37])
        self.assertEqual(expected[2:4], [0, 1])

    def test_interleaved_frame_order(self):
        res = parse(build_container(48000, 2, [self.STEREO_PKT]))
        samples = res["first_samples"]
        for frame in range(0, len(samples), 2):
            self.assertEqual(len(samples[frame:frame + 2]), 2)
        left = samples[0::2]
        right = samples[1::2]
        self.assertEqual(left, [-11, 0, -75, 4])
        self.assertEqual(right, [-37, 1, -121, 8])

    def test_state_persists_per_channel(self):
        p1 = bytes([0x73, 0x9A, 0x21, 0xCC])
        p2 = bytes([0x55, 0xAA, 0x0F, 0xF0])
        split = parse(build_container(48000, 2, [p1, p2]))
        joined = parse(build_container(48000, 2, [p1 + p2]))
        self.assertEqual(split["crc32"], joined["crc32"])
        self.assertEqual(split["samples"], joined["samples"])
        expected = reference_decode([p1, p2], 2)
        self.assertEqual(split["first_samples"], expected[:8])

    def test_empty_stereo_packet(self):
        p1 = bytes([0x73, 0x9A, 0x21, 0xCC])
        with_empty = parse(build_container(48000, 2, [b"", p1]))
        without = parse(build_container(48000, 2, [p1]))
        self.assertEqual(with_empty["crc32"], without["crc32"])
        self.assertEqual(with_empty["samples"], without["samples"])

    def test_stereo_zero_payload_is_silence(self):
        res = parse(build_container(48000, 2, [b"\x00\x00"]))
        self.assertEqual(res["samples"], 2)
        self.assertEqual(res["first_samples"], [0, 0, 0, 0])
        self.assertEqual(res["peak"], 0)


class TestContainerValidation(unittest.TestCase):
    def _assert_rejected(self, data):
        with self.assertRaises(MtfError):
            parse(data)

    def test_reject_bad_magic(self):
        self._assert_rejected(b"BADMAGIC" + b"\x00" * 16)

    def test_reject_short_header(self):
        self._assert_rejected(b"MTFADPCM" + b"\x00" * 7)
        self._assert_rejected(b"")

    def test_reject_non_bytes(self):
        self._assert_rejected("MTFADPCM" + "\x00" * 8)

    def test_reject_zero_sample_rate(self):
        self._assert_rejected(build_container(0, 1, [b"\x00"]))

    def test_reject_bad_channel_count(self):
        self._assert_rejected(build_container(8000, 3, [b"\x00"]))
        self._assert_rejected(build_container(8000, 0, [b"\x00"]))

    def test_reject_nonzero_flags(self):
        self._assert_rejected(build_container(8000, 1, [b"\x00"], flags=1))
        self._assert_rejected(build_container(8000, 2, [b"\x00\x00"], flags=0xFF))

    def test_reject_odd_stereo_packet(self):
        self._assert_rejected(build_container(48000, 2, [b"\x00\x00\x00"]))

    def test_accept_odd_mono_packet(self):
        res = parse(build_container(8000, 1, [b"\x00\x00\x00"]))
        self.assertEqual(res["samples"], 6)

    def test_reject_truncated_packet_header(self):
        header = b"MTFADPCM" + struct.pack("<HBBI", 8000, 1, 0, 1)
        self._assert_rejected(header + b"\x01\x00")

    def test_reject_truncated_packet_payload(self):
        header = b"MTFADPCM" + struct.pack("<HBBI", 8000, 1, 0, 1)
        self._assert_rejected(header + struct.pack("<I", 4) + b"\x00")

    def test_reject_trailing_bytes(self):
        good = build_container(8000, 1, [b"\x00"])
        self._assert_rejected(good + b"\x00")

    def test_reject_missing_packet(self):
        header = b"MTFADPCM" + struct.pack("<HBBI", 8000, 1, 0, 2)
        self._assert_rejected(header + struct.pack("<I", 1) + b"\x00")

    def test_zero_packets_is_empty_stream(self):
        res = parse(build_container(8000, 1, []))
        self.assertEqual(res["packets"], 0)
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["duration"], 0.0)
        self.assertEqual(res["crc32"], f"{0:08x}")

    def test_reject_huge_declared_packet_size(self):
        header = b"MTFADPCM" + struct.pack("<HBBI", 8000, 1, 0, 1)
        self._assert_rejected(header + struct.pack("<I", 0xFFFFFFFF))


if __name__ == "__main__":
    unittest.main()
