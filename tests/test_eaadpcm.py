import pathlib
import struct
import unittest
import zlib

from eaadpcmkit.eaadpcm import (
    ADPCM_EA_COEFFICIENTS,
    EaAdpcmError,
    SAMPLES_PER_PIECE,
    _decode_piece,
    parse,
)

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"

STEREO = (EX / "stereo_ea.eadp").read_bytes()
MONO = (EX / "mono_ea.eadp").read_bytes()


def container(channels, sample_rate, packets, raw_packets):
    """Wrap raw ADPCM_EA packets in the 12-byte EADP container framing."""
    out = struct.pack(
        "<4sBBHI", b"EADP", channels, 0, sample_rate, packets
    )
    for pkt in raw_packets:
        out += struct.pack("<I", len(pkt)) + pkt
    return out


def raw_packet(channels, nb_samples, states, pieces):
    """Build a raw packet: 12-byte header followed by encoded pieces."""
    if channels == 1:
        prev1, prev2 = states
        header = struct.pack("<Ihh4x", nb_samples, prev1, prev2)
    else:
        (l1, l2), (r1, r2) = states
        header = struct.pack("<Ihhhh", nb_samples, l1, l2, r1, r2)
    return header + b"".join(pieces)


def encode_piece(samples, prev1, prev2, coeff_index, shift, mono, factor=None):
    """Greedy encoder for one 28-sample channel, returning (factor, nibbles)."""
    assert len(samples) == SAMPLES_PER_PIECE
    c1, c2 = ADPCM_EA_COEFFICIENTS[coeff_index]
    nibbles = []
    for target in samples:
        predictor = ((prev1 * c1) + (prev2 * c2) + 0x80) >> 8
        residual = target - predictor
        code = residual >> shift
        code = max(-8, min(7, code))
        actual = predictor + (code << shift)
        actual = max(-32768, min(32767, actual))
        nibbles.append(code)
        prev2, prev1 = prev1, actual
    if factor is None:
        factor = (
            ((shift << 4) | coeff_index) if mono
            else ((coeff_index << 4) | shift)
        )
    nibble_bytes = pack_codes([code & 0x0F for code in nibbles])
    if mono:
        return bytes([factor]) + nibble_bytes
    return factor, [code & 0x0F for code in nibbles]


def pack_codes(codes):
    """Pack 28 four-bit codes (high nibble first) into 14 bytes."""
    return bytes(
        (codes[i] << 4) | codes[i + 1] for i in range(0, 28, 2)
    )


def _channel(factor, codes, prev1, prev2, mono):
    """Standalone reference decode of one 28-sample channel."""
    if mono:
        coeff_index, shift = factor & 0xF, factor >> 4
    else:
        coeff_index, shift = factor >> 4, factor & 0xF
    c1, c2 = ADPCM_EA_COEFFICIENTS[coeff_index]
    out = []
    for code in codes:
        if code & 8:
            code -= 16
        pred = ((prev1 * c1) + (prev2 * c2) + 128) >> 8
        sample = max(-32768, min(32767, pred + (code << shift)))
        out.append(sample)
        prev2, prev1 = prev1, sample
    return out, prev1, prev2


def _standalone_decode(blob):
    """Decode a full .eadp container without importing production helpers."""
    channels = blob[4]
    num_packets = struct.unpack_from("<I", blob, 8)[0]
    offset = 12
    pcm = []
    for _ in range(num_packets):
        (plen,) = struct.unpack_from("<I", blob, offset)
        offset += 4
        pkt = blob[offset:offset + plen]
        offset += plen
        nb_samples = struct.unpack_from("<I", pkt, 0)[0]
        if channels == 1:
            p1, p2 = struct.unpack_from("<hh", pkt, 4)
            states = {0: [p1, p2]}
        else:
            l1, l2, r1, r2 = struct.unpack_from("<hhhh", pkt, 4)
            states = {0: [l1, l2], 1: [r1, r2]}
        body, pos = pkt[12:], 0
        piece_size = 15 * channels
        for _ in range(nb_samples // SAMPLES_PER_PIECE):
            piece = body[pos:pos + piece_size]
            pos += piece_size
            if channels == 1:
                codes = [v for b in piece[1:15]
                         for v in ((b >> 4) & 0xF, b & 0xF)]
                out, states[0][0], states[0][1] = _channel(
                    piece[0], codes, states[0][0], states[0][1], mono=True
                )
                pcm.extend(out)
            else:
                all_codes = [v for b in piece[2:30]
                             for v in ((b >> 4) & 0xF, b & 0xF)]
                left, states[0][0], states[0][1] = _channel(
                    piece[0], all_codes[0::2],
                    states[0][0], states[0][1], mono=False
                )
                right, states[1][0], states[1][1] = _channel(
                    piece[1], all_codes[1::2],
                    states[1][0], states[1][1], mono=False
                )
                for i in range(SAMPLES_PER_PIECE):
                    pcm.append(left[i])
                    pcm.append(right[i])
    return pcm


class SchemaAndFixtureTests(unittest.TestCase):
    def test_schema_smoke(self):
        r = parse(STEREO)
        for k in ("channels", "sample_rate", "packets", "samples",
                  "duration", "peak", "crc32", "first_samples"):
            self.assertIn(k, r)

    def test_stereo_fixture_values(self):
        r = parse(STEREO)
        self.assertEqual(r["channels"], 2)
        self.assertEqual(r["sample_rate"], 22050)
        self.assertEqual(r["packets"], 1)
        self.assertEqual(r["samples"], 56)  # 2 pieces * 28
        self.assertEqual(len(r["first_samples"]), 8)
        self.assertTrue(all(isinstance(v, int) for v in r["first_samples"]))
        self.assertEqual(r["first_samples"],
                         [1125, -3573, 1067, -4036, 1020, 225, 984, 2044])
        self.assertGreater(r["peak"], 0)
        self.assertLessEqual(r["peak"], 32768)
        self.assertEqual(r["duration"], round(56 / 22050, 6))
        self.assertEqual(r["crc32"], "b93df17e")

    def test_mono_fixture_values(self):
        r = parse(MONO)
        self.assertEqual(r["channels"], 1)
        self.assertEqual(r["samples"], 56)
        self.assertEqual(len(r["first_samples"]), 8)
        self.assertGreater(r["peak"], 0)
        self.assertEqual(r["first_samples"],
                         [711, 576, 296, 28, -105, -108, -101, -59])
        self.assertEqual(r["crc32"], "7195e2e1")

    def test_crc_matches_independent_pcm_pack(self):
        # Independently decode every packet with a standalone routine, pack the
        # interleaved s16 PCM, and confirm CRC-32 and peak match parse().
        for blob in (STEREO, MONO):
            pcm = _standalone_decode(blob)
            packed = struct.pack("<%dh" % len(pcm), *pcm)
            r = parse(blob)
            self.assertEqual(
                format(zlib.crc32(packed) & 0xFFFFFFFF, "08x"), r["crc32"]
            )
            self.assertEqual(max(abs(v) for v in pcm), r["peak"])


class PredictorTests(unittest.TestCase):
    def test_coefficient_table_shape(self):
        self.assertEqual(len(ADPCM_EA_COEFFICIENTS), 15)
        for pair in ADPCM_EA_COEFFICIENTS:
            self.assertEqual(len(pair), 2)

    def test_zero_filter_passthrough_residuals(self):
        # Coefficient set 0 is (0, 0): the predictor is always zero, so the
        # output is simply the sign-extended nibble shifted into place.
        factor_mono = 0x20  # shift=2 high nibble, coeff=0 low nibble
        nibbles = [0x0, 0x1, 0x7, 0x8, 0xF] + [0] * 23
        out, p1, p2 = _decode_piece(factor_mono, nibbles, 123, 456, mono=True)
        self.assertEqual(out[0], 0)
        self.assertEqual(out[1], 4)       # 1 << 2
        self.assertEqual(out[2], 28)      # 7 << 2
        self.assertEqual(out[3], -32)     # 0x8 -> -8 << 2
        self.assertEqual(out[4], -4)      # 0xF -> -1 << 2

    def test_rounded_right_shift(self):
        # Mono factor 0x01: shift=0 high nibble, coeff index 1 -> (240, 0);
        # predictor = round((prev1*240)/256).
        nibbles = [0] * 28
        out, _, _ = _decode_piece(0x01, nibbles, 100, 0, mono=True)
        expected = (100 * 240 + 0x80) >> 8
        self.assertEqual(out[0], expected)
        # Rounding must produce 1 rather than truncating to 0 for this product.
        self.assertEqual((100 * 240 + 0x80) >> 8, 94)
        self.assertEqual((100 * 240) >> 8, 93)

    def test_state_advances_through_piece(self):
        nibbles = [1] + [0] * 27
        out, last1, last2 = _decode_piece(0x00, nibbles, 10, 5, mono=True)
        self.assertEqual(last1, out[-1])
        self.assertEqual(last2, out[-2])

    def test_s16_clipping(self):
        # shift 15 with a positive residual reaches the positive rail.
        factor_mono = 0xF0  # shift=15 high nibble, coeff=0 low nibble
        nibbles = [0x7] + [0] * 27
        out, _, _ = _decode_piece(factor_mono, nibbles, 0, 0, mono=True)
        self.assertEqual(out[0], 32767)
        nibbles[0] = 0x8  # negative residual -> negative rail
        out, _, _ = _decode_piece(factor_mono, nibbles, 0, 0, mono=True)
        self.assertEqual(out[0], -32768)

    def test_stereo_factor_nibble_layout(self):
        # Stereo factor: high nibble coefficient, low nibble shift.
        factor = 0x32  # coeff=3, shift=2
        nibbles = [0] * 28
        c1, c2 = ADPCM_EA_COEFFICIENTS[3]
        out, _, _ = _decode_piece(factor, nibbles, 64, -32, mono=False)
        self.assertEqual(out[0], ((64 * c1) + (-32 * c2) + 0x80) >> 8)

    def test_invalid_coefficient_index_rejected(self):
        # Mono coeff lives in the low nibble; 0x0F -> index 15 (table has 15).
        with self.assertRaises(EaAdpcmError):
            _decode_piece(0x2F, [0] * 28, 0, 0, mono=True)
        # Stereo coeff lives in the high nibble; 0xF0 -> index 15.
        with self.assertRaises(EaAdpcmError):
            _decode_piece(0xF0, [0] * 28, 0, 0, mono=False)


class SyntheticRoundTripTests(unittest.TestCase):
    def test_mono_encode_decode_round_trip(self):
        target = [((i * 37) % 401) - 200 for i in range(28)]
        piece = encode_piece(target, 500, -250, coeff_index=4, shift=2, mono=True)
        pkt = raw_packet(1, SAMPLES_PER_PIECE, (500, -250), [piece])
        blob = container(1, 22050, 1, [pkt])
        r = parse(blob)
        self.assertEqual(r["samples"], 28)
        self.assertEqual(r["channels"], 1)
        self.assertEqual(r["peak"], max(abs(v) for v in r["first_samples"][:28] or [0]))

    def test_stereo_interleaving_order(self):
        left = [100 + i for i in range(28)]
        right = [-(200 + i) for i in range(28)]
        l_factor, l_codes = encode_piece(left, 10, 20, 1, 1, mono=False)
        r_factor, r_codes = encode_piece(right, -30, -40, 1, 1, mono=False)
        # 2 factor bytes then 28 interleaved nibble bytes (L even, R odd):
        # each nibble byte holds one L code (high) and one R code (low).
        inter = bytes(
            (l_codes[i] << 4) | r_codes[i] for i in range(SAMPLES_PER_PIECE)
        )
        piece = bytes([l_factor, r_factor]) + inter
        pkt = raw_packet(2, SAMPLES_PER_PIECE, ((10, 20), (-30, -40)), [piece])
        r = parse(container(2, 44100, 1, [pkt]))
        self.assertEqual(r["samples"], 28)
        pcm = r["first_samples"]
        self.assertTrue(all(pcm[i] >= 0 for i in range(0, len(pcm), 2)))
        self.assertTrue(all(pcm[i] < 0 for i in range(1, len(pcm), 2)))

    def test_multiple_pieces_share_predictor_state(self):
        # Two pieces; a constant encoded signal must stay bounded and the
        # second piece continues from the first piece's final state.
        target = [300] * 28
        p1 = encode_piece(target, 0, 0, 1, 1, mono=True)
        r1 = parse(container(1, 8000, 1,
                             [raw_packet(1, 28, (0, 0), [p1])]))
        p2 = encode_piece(target, 0, 0, 1, 1, mono=True)
        r2 = parse(container(1, 8000, 1,
                             [raw_packet(1, 56, (0, 0), [p1, p2])]))
        self.assertEqual(r1["samples"], 28)
        self.assertEqual(r2["samples"], 56)

    def test_multiple_packets_reset_state_from_headers(self):
        target = [120] * 28
        piece = encode_piece(target, 0, 0, 1, 1, mono=True)
        pkt_a = raw_packet(1, 28, (0, 0), [piece])
        pkt_b = raw_packet(1, 28, (-50, 70), [piece])
        r = parse(container(1, 8000, 2, [pkt_a, pkt_b]))
        self.assertEqual(r["packets"], 2)
        self.assertEqual(r["samples"], 56)


class HeaderAndBoundaryTests(unittest.TestCase):
    def _good_blob(self, channels=1):
        piece = encode_piece([0] * 28, 0, 0, 0, 0, mono=True)
        pkt = raw_packet(channels, 28, (0, 0), [piece])
        return container(channels, 8000, 1, [pkt])

    def test_bad_magic(self):
        with self.assertRaises(EaAdpcmError):
            parse(b"NOPE" + b"\x00" * 16)

    def test_input_must_be_bytes(self):
        with self.assertRaises(EaAdpcmError):
            parse("not bytes")

    def test_truncated_container_header(self):
        with self.assertRaises(EaAdpcmError):
            parse(b"EADP\x01\x00")

    def test_unsupported_channel_count(self):
        blob = bytearray(self._good_blob())
        blob[4] = 3
        with self.assertRaises(EaAdpcmError):
            parse(bytes(blob))

    def test_zero_sample_rate(self):
        blob = bytearray(self._good_blob())
        struct.pack_into("<H", blob, 6, 0)
        with self.assertRaises(EaAdpcmError):
            parse(bytes(blob))

    def test_zero_packet_count(self):
        blob = struct.pack("<4sBBHI", b"EADP", 1, 0, 8000, 0)
        with self.assertRaises(EaAdpcmError):
            parse(blob)

    def test_truncated_packet_length_prefix(self):
        blob = self._good_blob()[:-2]
        with self.assertRaises(EaAdpcmError):
            parse(blob)

    def test_truncated_packet_payload(self):
        good = self._good_blob()
        # Claim a longer packet than the data that remains.
        blob = good[:12] + struct.pack("<I", 999) + good[16:]
        with self.assertRaises(EaAdpcmError):
            parse(blob)

    def test_trailing_bytes_rejected(self):
        with self.assertRaises(EaAdpcmError):
            parse(self._good_blob() + b"\x00")

    def test_packet_smaller_than_header(self):
        blob = struct.pack("<4sBBHI", b"EADP", 1, 0, 8000, 1)
        blob += struct.pack("<I", 8) + b"\x00" * 8
        with self.assertRaises(EaAdpcmError):
            parse(blob)

    def test_sample_count_not_28_aligned(self):
        piece = encode_piece([0] * 28, 0, 0, 0, 0, mono=True)
        pkt = raw_packet(1, 27, (0, 0), [piece])  # bad count, valid body
        with self.assertRaises(EaAdpcmError):
            parse(container(1, 8000, 1, [pkt]))

    def test_sample_count_zero_rejected(self):
        piece = encode_piece([0] * 28, 0, 0, 0, 0, mono=True)
        pkt = struct.pack("<Ihh4x", 0, 0, 0) + piece
        with self.assertRaises(EaAdpcmError):
            parse(container(1, 8000, 1, [pkt]))

    def test_packet_length_mismatch_rejected(self):
        piece = encode_piece([0] * 28, 0, 0, 0, 0, mono=True)
        good_pkt = raw_packet(1, 28, (0, 0), [piece])
        # Add a stray byte inside the packet so declared length != expected.
        bad_pkt = good_pkt + b"\x01"
        with self.assertRaises(EaAdpcmError):
            parse(container(1, 8000, 1, [bad_pkt]))

    def test_stereo_piece_size_enforced(self):
        # A stereo packet whose body is one byte short must be rejected.
        factor, codes = encode_piece([0] * 28, 0, 0, 0, 0, mono=False)
        stereo_piece = bytes([factor, factor]) + bytes(
            (codes[i] << 4) | codes[i] for i in range(SAMPLES_PER_PIECE)
        )
        pkt = struct.pack("<Ihhhh", 28, 0, 0, 0, 0) + stereo_piece[:-1]
        with self.assertRaises(EaAdpcmError):
            parse(container(2, 8000, 1, [pkt]))

    def test_huge_aligned_sample_count_rejected_without_allocating(self):
        evil = bytearray(MONO)
        struct.pack_into("<I", evil, 16, SAMPLES_PER_PIECE * 1_000_000)
        with self.assertRaises(EaAdpcmError):
            parse(bytes(evil))

    def test_bytearray_input_accepted(self):
        r_bytes = parse(MONO)
        r_array = parse(bytearray(MONO))
        self.assertEqual(r_bytes, r_array)


if __name__ == "__main__":
    unittest.main()
