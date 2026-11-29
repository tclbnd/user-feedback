import struct
import unittest
import zlib
from pathlib import Path

from amvadpcmkit.amvadpcm import (
    AMV_MAX_SAMPLES,
    AmvAdpcmError,
    decode_packet,
    parse,
)


def make_packet(predictor, step_index, coded_samples, payload,
                reserved3=0, reserved6_7=b"\x00\x00"):
    """Build a raw ADPCM_IMA_AMV packet with an 8-byte state header."""
    header = struct.pack("<hBBH", predictor, step_index, reserved3, coded_samples)
    header = header[:6] + bytes(reserved6_7)
    return header + bytes(payload)


def make_container(sample_rate, packets, rate_override=None):
    out = b"AMVA" + struct.pack("<II",
                                sample_rate if rate_override is None else rate_override,
                                len(packets))
    for packet in packets:
        out += struct.pack("<I", len(packet)) + packet
    return out


def even_packet_data(step_index=0, samples=4):
    """Header + nibble payload for an even number of zero-delta samples."""
    payload = bytes(samples // 2)
    return make_packet(0, step_index, samples, payload)


class TestAmvAdpcm(unittest.TestCase):
    def test_examples_basic(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        for path in sorted(ex_dir.glob("*.amva")):
            res = parse(path.read_bytes())
            self.assertEqual(res["channels"], 1)
            self.assertIn("crc32", res)

    def test_reject_bad_magic(self):
        with self.assertRaises(AmvAdpcmError):
            parse(b"NOPE" + b"\x00" * 16)

    # ------------------------------------------------------------------
    # Example-file parity: every reported field for both sample streams.
    # ------------------------------------------------------------------
    def test_dual_example_full_decode(self):
        data = (Path(__file__).resolve().parent.parent
                / "examples" / "amv_dual.amva").read_bytes()
        res = parse(data)
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["sample_rate"], 22050)
        self.assertEqual(res["packets"], 2)
        self.assertEqual(res["samples"], 44)
        self.assertEqual(res["packet_samples"], [24, 20])
        self.assertEqual(res["duration"], round(44 / 22050, 6))
        self.assertEqual(res["peak"], 23447)
        self.assertEqual(res["first_samples"],
                         [931, 997, 1154, 1348, 1061, 1482, 1987, 3007])
        self.assertEqual(res["crc32"], "c5b9ed71")

    def test_odd_example_full_decode(self):
        data = (Path(__file__).resolve().parent.parent
                / "examples" / "amv_odd.amva").read_bytes()
        res = parse(data)
        self.assertEqual(res["packets"], 2)
        self.assertEqual(res["samples"], 16)
        self.assertEqual(res["packet_samples"], [15, 1])
        self.assertEqual(res["first_samples"],
                         [482, 478, 512, 490, 461, 436, 453, 419])
        self.assertEqual(res["peak"], 512)
        self.assertEqual(res["crc32"], "570619a6")

    # ------------------------------------------------------------------
    # Nibble-level IMA ADPCM state machine behaviour.
    # ------------------------------------------------------------------
    def test_even_samples_low_nibble_first(self):
        # Two nibbles per byte: low nibble (0x3) then high nibble (0x5).
        packet = make_packet(0, 0, 2, b"\x53")
        samples = decode_packet(packet)
        self.assertEqual(len(samples), 2)
        # nibble 0x3 at step 7: diff = (7>>3) + (7>>2) + (7>>1) = 0+1+3 = 4
        self.assertEqual(samples[0], 4)
        # IDX[3] = -1, index clamps at 0 so step stays 7. Nibble 0x5
        # (magnitude 0b101): diff = (7>>3) + 7 + (7>>2) = 0+7+1 = 8 -> 12.
        self.assertEqual(samples[1], 12)

    def test_odd_sample_ignores_padding_high_nibble(self):
        # One coded sample; the high nibble (0xF) is padding and never read.
        odd = make_packet(0, 0, 1, b"\xF3")
        # low nibble 0x3 at step 7 -> diff 4 -> predictor 4
        self.assertEqual(decode_packet(odd), [4])
        # An even packet using that same byte consumes the high nibble too;
        # the state machine output also exercises the step-index walk/clamp.
        even_packet = make_packet(0, 0, 2, b"\xF3")
        even_out = decode_packet(even_packet)
        self.assertEqual(even_out[0], 4)
        self.assertEqual(even_out[1], -7)

    def test_negative_nibble_and_peak_statistics(self):
        # nibble 0x0B = negative, magnitude 3 at step 7 -> diff 4 -> -4.
        packet = make_packet(0, 0, 1, b"\x0B")
        self.assertEqual(decode_packet(packet), [-4])
        res = parse(make_container(8000, [packet]))
        self.assertEqual(res["samples"], 1)
        self.assertEqual(res["peak"], 4)
        self.assertEqual(res["first_samples"], [-4])

    def test_saturation_clips_to_int16_extremes(self):
        # Positive saturation: start at max, positive full-scale nibble 0x7.
        pos = make_packet(32767, 88, 1, b"\x07")
        self.assertEqual(decode_packet(pos), [32767])
        # Negative saturation: start at min, negative full-scale nibble 0xF.
        neg = make_packet(-32768, 88, 1, b"\x0F")
        self.assertEqual(decode_packet(neg), [-32768])
        res = parse(make_container(8000, [pos, neg]))
        self.assertEqual(res["peak"], 32768)
        self.assertEqual(res["first_samples"], [32767, -32768])

    def test_step_index_walks_and_clamps(self):
        # Repeated full-scale positive nibbles push the index up to 88 and
        # keep it there instead of running off the table.
        payload = bytes([0x77]) * 8
        packet = make_packet(0, 86, 16, payload)
        samples = decode_packet(packet)
        self.assertEqual(len(samples), 16)
        self.assertEqual(max(samples), 32767)
        # Nibble 0xF repeatedly should clamp the index at zero as well.
        packet_low = make_packet(0, 1, 4, bytes([0xFF, 0xFF]))
        samples_low = decode_packet(packet_low)
        self.assertEqual(len(samples_low), 4)
        self.assertGreaterEqual(samples_low[-1], -32768)

    def test_reserved_fields_are_isolated(self):
        plain = even_packet_data(samples=4)
        noisy = make_packet(0, 0, 4, bytes(2),
                            reserved3=0xAB, reserved6_7=b"\xCD\xEF")
        self.assertEqual(decode_packet(noisy), decode_packet(plain))

    def test_packet_state_resets_between_packets(self):
        p1 = make_packet(100, 5, 2, b"\x00")
        p2 = make_packet(100, 5, 2, b"\x00")
        res = parse(make_container(8000, [p1, p2]))
        self.assertEqual(res["packet_samples"], [2, 2])
        self.assertEqual(res["samples"], 4)
        # Both packets start from the same header state, so outputs repeat.
        self.assertEqual(res["first_samples"][:2],
                         res["first_samples"][2:4])

    def test_multi_packet_concatenation_and_crc(self):
        p1 = make_packet(0, 0, 2, b"\x53")
        # Second packet resets state: nibble B (low) at step 7 -> diff 4.
        p2 = make_packet(0, 0, 1, b"\x0B")
        res = parse(make_container(8000, [p1, p2]))
        pcm = [4, 12, -4]
        self.assertEqual(res["samples"], 3)
        self.assertEqual(res["packet_samples"], [2, 1])
        self.assertEqual(res["duration"], round(3 / 8000, 6))
        self.assertEqual(res["peak"], 12)
        self.assertEqual(res["first_samples"], pcm)
        expected_crc = f"{zlib.crc32(struct.pack('<3h', *pcm)) & 0xFFFFFFFF:08x}"
        self.assertEqual(res["crc32"], expected_crc)

    def test_empty_container_zero_packets(self):
        res = parse(make_container(22050, []))
        self.assertEqual(res["packets"], 0)
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["packet_samples"], [])
        self.assertEqual(res["duration"], 0.0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["crc32"], "00000000")

    def test_in_packet_sample_cap_truncation(self):
        # Declare more samples than the FFmpeg cap but supply data only for
        # the capped amount; decoding truncates at AMV_MAX_SAMPLES.
        declared = AMV_MAX_SAMPLES + 16
        payload = bytes(AMV_MAX_SAMPLES // 2)
        packet = make_packet(0, 0, declared, payload)
        samples = decode_packet(packet)
        self.assertEqual(len(samples), AMV_MAX_SAMPLES)
        # Zero nibbles keep every sample at the initial predictor.
        self.assertTrue(all(s == 0 for s in samples))

    # ------------------------------------------------------------------
    # Malformed input interception.
    # ------------------------------------------------------------------
    def test_reject_invalid_input_type(self):
        with self.assertRaises(AmvAdpcmError):
            parse("not bytes")

    def test_reject_truncated_container_header(self):
        with self.assertRaises(AmvAdpcmError):
            parse(b"AMVA" + b"\x00\x00")

    def test_reject_zero_sample_rate(self):
        with self.assertRaises(AmvAdpcmError):
            parse(make_container(0, [even_packet_data()], rate_override=0))

    def test_reject_out_of_range_step_index(self):
        packet = make_packet(0, 89, 1, b"\x00")
        with self.assertRaises(AmvAdpcmError):
            decode_packet(packet)
        with self.assertRaises(AmvAdpcmError):
            parse(make_container(8000, [packet]))

    def test_reject_zero_coded_samples(self):
        # A coded count of zero leaves no legal samples to emit.
        packet = make_packet(0, 0, 0, b"")
        with self.assertRaises(AmvAdpcmError):
            decode_packet(packet)

    def test_reject_short_packet_header(self):
        with self.assertRaises(AmvAdpcmError):
            decode_packet(b"\x00" * 7)

    def test_reject_short_packet_payload(self):
        # 3 samples need 2 data bytes but only one is present.
        packet = make_packet(0, 0, 3, b"\x00")
        with self.assertRaises(AmvAdpcmError):
            decode_packet(packet)

    def test_reject_dirty_packet_payload_bytes(self):
        # 1 sample needs 1 data byte; a second byte is trailing dirt.
        packet = make_packet(0, 0, 1, b"\x00\x00")
        with self.assertRaises(AmvAdpcmError):
            decode_packet(packet)

    def test_reject_container_truncated_length_prefix(self):
        data = b"AMVA" + struct.pack("<II", 8000, 1) + b"\x00\x00"
        with self.assertRaises(AmvAdpcmError):
            parse(data)

    def test_reject_container_truncated_packet_body(self):
        packet = even_packet_data()
        data = b"AMVA" + struct.pack("<II", 8000, 1)
        data += struct.pack("<I", len(packet)) + packet[:-2]
        with self.assertRaises(AmvAdpcmError):
            parse(data)

    def test_reject_declared_packet_smaller_than_header(self):
        data = b"AMVA" + struct.pack("<II", 8000, 1)
        data += struct.pack("<I", 4) + b"\x00\x00\x00\x00"
        with self.assertRaises(AmvAdpcmError):
            parse(data)

    def test_reject_container_trailing_dirty_bytes(self):
        good = make_container(8000, [even_packet_data()])
        with self.assertRaises(AmvAdpcmError):
            parse(good + b"\xDE\xAD")


if __name__ == "__main__":
    unittest.main()
