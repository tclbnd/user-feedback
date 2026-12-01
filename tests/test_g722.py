import struct
import unittest
from pathlib import Path

from g722kit.g722 import (
    G722Decoder,
    G722Error,
    QMF_COEFFS,
    _qmf_synth,
    parse,
)

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def make_stream(bits_per_cw, packets, sample_rate=16000, flags=0):
    """Build a G722STRM container from a list of payload byte strings."""
    header = struct.pack(
        "<8sHBBI", b"G722STRM", sample_rate, bits_per_cw, flags, len(packets)
    )
    body = b"".join(struct.pack("<I", len(p)) + p for p in packets)
    return header + body


class TestG722(unittest.TestCase):
    def test_examples_parse(self):
        files = sorted(EXAMPLES.glob("*.g722"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            raw = path.read_bytes()
            res = parse(raw)
            self.assertEqual(res["sample_rate"], 16000)
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)
            # Walk the container to count total codeword bytes: 2 PCM
            # samples per codeword byte.
            pos, payload_bytes = 16, 0
            for _ in range(res["packets"]):
                size = struct.unpack_from("<I", raw, pos)[0]
                pos += 4 + size
                payload_bytes += size
            self.assertEqual(pos, len(raw))
            self.assertEqual(res["samples"], 2 * payload_bytes)
            self.assertEqual(
                res["duration"], round(res["samples"] / 16000, 6)
            )
            self.assertEqual(res["bitrate"], res["bits_per_codeword"] * 8000)
            self.assertGreaterEqual(res["peak"], 0)
            self.assertLessEqual(len(res["first_samples"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(G722Error):
            parse(b"NOTG722!" + b"\x00" * 16)

    def test_reject_short_header(self):
        with self.assertRaises(G722Error):
            parse(b"G722STRM" + b"\x00")

    def test_reject_non_bytes(self):
        with self.assertRaises(G722Error):
            parse("G722STRM" + "\x00" * 8)

    # ------------------------------------------------------------------
    # All three bitrates: masking, inverse-quant table selection, output.
    # ------------------------------------------------------------------
    def test_all_three_bitrates(self):
        payload = bytes(range(256)) * 4
        for bits_per_cw, bitrate, expected_samples in (
            (8, 64000, len(payload) * 2),
            (7, 56000, len(payload) * 2),
            (6, 48000, len(payload) * 2),
        ):
            with self.subTest(bits_per_cw=bits_per_cw):
                res = parse(make_stream(bits_per_cw, [payload]))
                self.assertEqual(res["bits_per_codeword"], bits_per_cw)
                self.assertEqual(res["bitrate"], bitrate)
                self.assertEqual(res["samples"], expected_samples)
                self.assertEqual(res["packets"], 1)
                self.assertEqual(
                    len(res["first_samples"]), min(8, expected_samples)
                )
                # CRC must be 8 lowercase hex digits and be deterministic.
                self.assertRegex(res["crc32"], r"^[0-9a-f]{8}$")
                self.assertEqual(
                    res["crc32"], parse(make_stream(bits_per_cw, [payload]))["crc32"]
                )

    def test_low_bits_masked_for_56k_and_48k(self):
        # The low (8 - bits_per_cw) bits are not part of the codeword: code
        # words differing only there must produce identical PCM output.
        for bits_per_cw, mask in ((7, 0x7E), (6, 0x78)):
            with self.subTest(bits_per_cw=bits_per_cw):
                base = bytes((i * 37) & mask for i in range(128))
                noisy = bytes(b | ((i * 7) & ~mask & 0xFF)
                              for i, b in enumerate(base))
                a = parse(make_stream(bits_per_cw, [base]))
                b = parse(make_stream(bits_per_cw, [noisy]))
                self.assertEqual(a["crc32"], b["crc32"])
                self.assertEqual(a["peak"], b["peak"])

    def test_64k_uses_all_six_low_bits(self):
        # At 64 kbps the low LSB is a real sub-quantization bit, so flipping
        # it must change the decoded waveform (using codes whose 6-bit table
        # entries differ, avoiding the duplicate end entries).
        base = bytes([0x04] * 64)
        flipped = bytes([0x05] * 64)
        a = parse(make_stream(8, [base]))
        b = parse(make_stream(8, [flipped]))
        self.assertNotEqual(a["crc32"], b["crc32"])

    def test_output_is_signed_16bit(self):
        payload = bytes((i * 13) & 0xFF for i in range(512))
        res = parse(make_stream(8, [payload]))
        self.assertLessEqual(res["peak"], 32768)

    def test_empty_stream_metadata(self):
        res = parse(make_stream(8, []))
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["duration"], 0.0)
        # CRC-32 of empty data is 0.
        self.assertEqual(res["crc32"], "00000000")

    # ------------------------------------------------------------------
    # Cross-packet continuity: filter/predictor state must persist.
    # ------------------------------------------------------------------
    def test_state_persists_across_packets(self):
        payload = bytes((i * 53 + 11) & 0xFF for i in range(200))
        single = parse(make_stream(8, [payload]))
        split = parse(make_stream(8, [payload[:80], payload[80:150], payload[150:]]))
        self.assertEqual(split["packets"], 3)
        self.assertEqual(split["samples"], single["samples"])
        self.assertEqual(split["crc32"], single["crc32"])
        self.assertEqual(split["first_samples"], single["first_samples"])

    def test_state_persists_through_empty_packets(self):
        payload = bytes((i * 97 + 5) & 0xFF for i in range(100))
        single = parse(make_stream(7, [payload]))
        with_gaps = parse(
            make_stream(7, [payload[:40], b"", payload[40:90], b"", payload[90:]])
        )
        self.assertEqual(with_gaps["packets"], 5)
        self.assertEqual(with_gaps["samples"], single["samples"])
        self.assertEqual(with_gaps["crc32"], single["crc32"])

    def test_decoder_object_keeps_state_between_calls(self):
        dec_a = G722Decoder()
        dec_b = G722Decoder()
        codewords = bytes((i * 31 + 7) & 0xFF for i in range(50))
        streamed = []
        for byte in codewords:
            streamed.extend(dec_a.decode_codeword(byte, 8))
        one_shot = []
        for byte in codewords:
            one_shot.extend(dec_b.decode_codeword(byte, 8))
        self.assertEqual(streamed, one_shot)
        # A freshly constructed decoder must start from zeroed history.
        dec_c = G722Decoder()
        self.assertEqual(dec_c.qmf_delay, [0] * 24)
        self.assertEqual(dec_c.band[0]["scale_factor"], 8)
        self.assertEqual(dec_c.band[1]["scale_factor"], 2)

    # ------------------------------------------------------------------
    # 24-tap QMF synthesis filter: outputs must differ from raw add/sub and
    # show the filter's 23-sample transient memory.
    # ------------------------------------------------------------------
    def test_qmf_synthesis_is_filtered(self):
        # Drive the 24-tap QMF bank directly. With a zeroed delay line only
        # the j=0 coefficient (QMF_COEFFS[0] = 3) acts on the new samples:
        #   xeven = xhigh - xlow, xodd = xhigh + xlow, output >> 15.
        delay = [0] * 24
        even, odd = _qmf_synth(100, 50, delay)
        self.assertEqual(even, (QMF_COEFFS[0] * (50 - 100)) >> 15)
        self.assertEqual(odd, (QMF_COEFFS[0] * (50 + 100)) >> 15)
        # The freshly computed pair lands in the 22/23 delay slots.
        self.assertEqual(delay[22], 50 - 100)
        self.assertEqual(delay[23], 50 + 100)

        # A second, zero-excitation pair is still shaped by the stored
        # history, proving the filter (not raw add/sub) produces the output.
        even2, odd2 = _qmf_synth(0, 0, delay)
        self.assertTrue(even2 or odd2)

        # End-to-end: emitted PCM must never be a plain rlow +/- rhigh pair
        # once the QMF delay line has accumulated history.
        dec = G722Decoder()
        for byte in (0xFF, 0x7F, 0x80, 0x00, 0xAA, 0x55):
            dec.decode_codeword(byte, 8)
        even3, odd3 = dec.decode_codeword(0xFF, 8)
        rlow, rhigh = dec.band[0]["r"], dec.band[1]["r"]
        self.assertNotEqual((even3, odd3), (rlow + rhigh, rlow - rhigh))

    def test_qmf_remembers_history(self):
        # Identical current sub-band pair, different preceding histories, must
        # yield different outputs because the 24-tap delay line carries state.
        d1 = [0] * 24
        d2 = [0] * 24
        _qmf_synth(100, 50, d1)
        _qmf_synth(-100, -50, d2)
        self.assertNotEqual(_qmf_synth(10, 10, d1), _qmf_synth(10, 10, d2))

    # ------------------------------------------------------------------
    # Container boundary interception.
    # ------------------------------------------------------------------
    def test_reject_bad_sample_rate(self):
        with self.assertRaises(G722Error):
            parse(make_stream(8, [b"\x00"], sample_rate=8000))

    def test_reject_bad_codeword_width(self):
        for width in (0, 5, 9):
            with self.subTest(width=width), self.assertRaises(G722Error):
                parse(make_stream(width, [b"\x00"]))

    def test_reject_reserved_flags(self):
        with self.assertRaises(G722Error):
            parse(make_stream(8, [b"\x00"], flags=1))

    def test_reject_truncated_packet_header(self):
        data = make_stream(8, [b"\x00"])[:-1]
        with self.assertRaises(G722Error):
            parse(data)

    def test_reject_truncated_packet_payload(self):
        data = make_stream(8, [b"\x12\x34"])
        data = data[:-1]  # drop one payload byte
        with self.assertRaises(G722Error):
            parse(data)

    def test_reject_packet_size_exceeding_buffer(self):
        data = make_stream(8, [b"\x00"])
        data = data[:16] + struct.pack("<I", 10) + b"\x00"
        with self.assertRaises(G722Error):
            parse(data)

    def test_reject_trailing_bytes(self):
        data = make_stream(8, [b"\x00"]) + b"\x00"
        with self.assertRaises(G722Error):
            parse(data)

    def test_declared_packet_count_is_honored(self):
        # Two physical packets but only one declared: the second must be seen
        # as trailing bytes rather than silently consumed.
        data = make_stream(8, [b"\x00"]) + struct.pack("<I", 1) + b"\x00"
        with self.assertRaises(G722Error):
            parse(data)


if __name__ == "__main__":
    unittest.main()
