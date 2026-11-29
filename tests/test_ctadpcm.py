import pathlib
import struct
import unittest
import zlib

from ctadpcmkit.ctadpcm import (
    ADAPTATION_TABLE,
    INITIAL_STEP,
    MIN_STEP,
    CtAdpcmError,
    _expand,
    parse,
)

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"
MONO = (EX / "ct_mono.ctad").read_bytes()
STEREO = (EX / "ct_stereo.ctad").read_bytes()


def _header(channels, reset=0, reserved=0, rate=22050, packets=1):
    return struct.pack("<4sBBHHH", b"CTAD", channels, reset, reserved, rate, packets)


def _container(channels, packets, rate=22050, reset=0, reserved=0, magic=b"CTAD"):
    out = [struct.pack("<4sBBHHH", magic, channels, reset, reserved, rate, len(packets))]
    for pkt in packets:
        out.append(struct.pack("<I", len(pkt)))
        out.append(pkt)
    return b"".join(out)


# Independent FFmpeg ADPCM_CT reference (written separately from the
# production decoder) used to cross-check whole-stream decoding.
def _ref_expand(state, nibble):
    pred, step = state
    nib_mag = nibble & 7
    nib_sign = nibble & 8
    diff = ((2 * nib_mag + 1) * step) >> 3
    pred = pred - diff if nib_sign else pred + diff
    pred = max(-32768, min(32767, pred))
    step = (ADAPTATION_TABLE[nib_mag] * step) >> 8
    if step < 16:
        step = 16
    state[0], state[1] = pred, step
    return pred


def _ref_parse(data, reset_per_packet, channels):
    num = struct.unpack_from("<H", data, 10)[0]
    pos = 12
    states = [[0, 512] for _ in range(channels)]
    pcm = []
    for _ in range(num):
        (plen,) = struct.unpack_from("<I", data, pos)
        pos += 4
        pkt = data[pos:pos + plen]
        pos += plen
        if reset_per_packet:
            states = [[0, 512] for _ in range(channels)]
        if channels == 1:
            for b in pkt:
                pcm.append(_ref_expand(states[0], b & 0x0F))
            for b in pkt:
                pcm.append(_ref_expand(states[0], b >> 4))
        else:
            left = [_ref_expand(states[0], b & 0x0F) for b in pkt]
            right = [_ref_expand(states[1], b >> 4) for b in pkt]
            for l, r in zip(left, right):
                pcm.extend((l, r))
    return pcm


class ConstantsTests(unittest.TestCase):
    def test_initial_step_matches_ffmpeg(self):
        # ff_adpcm_cta_init sets every channel step to 512.
        self.assertEqual(INITIAL_STEP, 512)
        self.assertEqual(MIN_STEP, 16)
        self.assertEqual(ADAPTATION_TABLE, (230, 230, 230, 230, 307, 409, 512, 614))


class ExpandNibbleTests(unittest.TestCase):
    def test_first_nibble_known_answer(self):
        # Fresh state (predictor 0, step 512), nibble 0x0A:
        # magnitude 2, sign set -> diff = (5 * 512) >> 3 = 320.
        state = [0, INITIAL_STEP]
        self.assertEqual(_expand(state, 0x0A), -320)
        self.assertEqual(state[0], -320)
        self.assertEqual(state[1], (230 * 512) >> 8)  # 460

    def test_second_nibble_chains_predictor_and_step(self):
        state = [0, INITIAL_STEP]
        _expand(state, 0x0A)
        # nibble 0x03: magnitude 3, positive, step now 460
        # diff = (7 * 460) >> 3 = 402 -> predictor -320 + 402 = 82
        self.assertEqual(_expand(state, 0x03), 82)
        self.assertEqual(state, [82, (230 * 460) >> 8])

    def test_step_has_floor_but_no_ceiling(self):
        # A magnitude-0 nibble scales the step by 230/256; from 17 that
        # yields 15, which must be clamped back up to MIN_STEP (16).
        state = [100, 17]
        _expand(state, 0x00)
        self.assertEqual(state[1], MIN_STEP)
        _expand(state, 0x00)
        self.assertEqual(state[1], MIN_STEP)
        # Repeated large-magnitude nibbles must let the step grow past
        # 32767; the old decoder wrongly capped it there and drifted.
        state = [0, INITIAL_STEP]
        for _ in range(12):
            _expand(state, 0x07)
        self.assertGreater(state[1], 32767)
        self.assertEqual(state[1], 18549575)

    def test_predictor_clamps_to_signed_16bit(self):
        state = [32000, 4000]
        _expand(state, 0x07)
        self.assertEqual(state[0], 32767)
        state = [-32000, 4000]
        _expand(state, 0x0F)
        self.assertEqual(state[0], -32768)

    def test_negative_and_positive_polarity(self):
        state = [1000, 1000]
        _expand(state, 0x08)  # magnitude 0, negative
        self.assertEqual(state[0], 1000 - (1000 >> 3))
        state = [1000, 1000]
        _expand(state, 0x00)  # magnitude 0, positive
        self.assertEqual(state[0], 1000 + (1000 >> 3))


class NibbleOrderTests(unittest.TestCase):
    def test_mono_low_nibbles_come_before_high_nibbles(self):
        data = _container(1, [bytes([0x3A, 0x7E])])
        result = parse(data)
        # Independently rebuild the expected sequence: all low nibbles,
        # then all high nibbles, sharing one evolving channel state.
        state = [0, INITIAL_STEP]
        expected = [_expand(state, 0x0A), _expand(state, 0x0E),
                    _expand(state, 0x03), _expand(state, 0x07)]
        self.assertEqual(result["first_samples"], expected)
        self.assertEqual(result["samples"], 4)

    def test_stereo_low_nibble_left_high_nibble_right(self):
        data = _container(2, [bytes([0x3A, 0x71])])
        result = parse(data)
        left_state = [0, INITIAL_STEP]
        right_state = [0, INITIAL_STEP]
        l0 = _expand(left_state, 0x0A)
        r0 = _expand(right_state, 0x03)
        l1 = _expand(left_state, 0x01)
        r1 = _expand(right_state, 0x07)
        self.assertEqual(result["first_samples"], [l0, r0, l1, r1])
        self.assertEqual(result["samples"], 2)
        self.assertNotEqual(l0, r0)


class PacketStateTests(unittest.TestCase):
    def test_state_continues_across_packets_when_reset_is_zero(self):
        pkt = bytes([0x3A, 0x7E, 0x91])
        data = _container(1, [pkt, pkt], reset=0)
        result = parse(data)
        # Independent reference keeps state across packets.
        self.assertEqual(result["first_samples"], _ref_parse(data, 0, 1)[:8])

    def test_reset_per_packet_reinitialises_state(self):
        pkt = bytes([0x3A, 0x7E, 0x91])
        reset_data = _container(1, [pkt, pkt], reset=1)
        cont_data = _container(1, [pkt, pkt], reset=0)
        reset_pcm = _ref_parse(reset_data, 1, 1)
        cont_pcm = _ref_parse(cont_data, 0, 1)
        self.assertEqual(parse(reset_data)["first_samples"], reset_pcm[:8])
        self.assertEqual(parse(cont_data)["first_samples"], cont_pcm[:8])
        # With a reset, packet 2 starts from a fresh state, so its first
        # decoded sample equals packet 1's first sample (-320 for 0x0A).
        self.assertEqual(reset_pcm[6], reset_pcm[0])
        # Without a reset, packet 2 continues the adapted state instead.
        self.assertNotEqual(cont_pcm[6], cont_pcm[0])
        self.assertNotEqual(reset_pcm, cont_pcm)

    def test_stereo_state_is_per_channel_and_continues(self):
        pkt_a = bytes([0x3A, 0x71, 0x8F])
        pkt_b = bytes([0xA3, 0x5E, 0xF7])
        data = _container(2, [pkt_a, pkt_b], reset=0)
        result = parse(data)
        expected = _ref_parse(data, 0, 2)
        self.assertEqual(result["first_samples"], expected[:8])
        self.assertEqual(result["samples"], 6)


class FullStreamTests(unittest.TestCase):
    def test_mono_example_matches_independent_reference(self):
        result = parse(MONO)
        expected_pcm = _ref_parse(MONO, reset_per_packet=0, channels=1)
        self.assertEqual(len(expected_pcm), 40)
        self.assertEqual(result["samples"], 40)
        self.assertEqual(result["channels"], 1)
        self.assertEqual(result["sample_rate"], 22050)
        self.assertEqual(result["packets"], 2)
        self.assertEqual(result["first_samples"], expected_pcm[:8])
        raw = struct.pack("<40h", *expected_pcm)
        self.assertEqual(result["crc32"], f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}")
        self.assertEqual(result["peak"], max(abs(s) for s in expected_pcm))
        self.assertEqual(result["duration"], round(40 / 22050, 6))

    def test_stereo_example_matches_independent_reference(self):
        result = parse(STEREO)
        expected_pcm = _ref_parse(STEREO, reset_per_packet=0, channels=2)
        self.assertEqual(len(expected_pcm), 36)
        self.assertEqual(result["samples"], 18)
        self.assertEqual(result["channels"], 2)
        self.assertEqual(result["sample_rate"], 44100)
        self.assertEqual(result["packets"], 2)
        self.assertEqual(result["first_samples"], expected_pcm[:8])
        raw = struct.pack("<36h", *expected_pcm)
        self.assertEqual(result["crc32"], f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}")
        self.assertEqual(result["peak"], max(abs(s) for s in expected_pcm))

    def test_first_samples_are_hand_verified(self):
        # Hand-computed from the documented FFmpeg ADPCM_CT formulas.
        self.assertEqual(parse(MONO)["first_samples"][0], -320)
        self.assertEqual(parse(STEREO)["first_samples"][:2], [192, 960])

    def test_synthetic_stream_agrees_with_reference_for_both_layouts(self):
        rng = bytearray()
        for seed in (1, 2, 3):
            rng.extend(bytes((seed * 73 + i * 37) & 0xFF for i in range(64)))
        for channels in (1, 2):
            for reset in (0, 1):
                packets = [bytes(rng[0:13]), bytes(rng[13:31]), bytes(rng[31:40])]
                data = _container(channels, packets, rate=8000, reset=reset)
                result = parse(data)
                expected = _ref_parse(data, reset, channels)
                self.assertEqual(result["first_samples"], expected[:8])
                self.assertEqual(result["samples"], len(expected) // channels)
                raw = struct.pack(f"<{len(expected)}h", *expected)
                self.assertEqual(result["crc32"],
                                 f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}")


class ValidationTests(unittest.TestCase):
    def test_input_type(self):
        with self.assertRaises(CtAdpcmError):
            parse("not bytes")  # type: ignore[arg-type]

    def test_missing_magic(self):
        with self.assertRaises(CtAdpcmError):
            parse(b"NOPE" + b"\x00" * 16)

    def test_short_header(self):
        for truncated in (b"", b"CTAD", b"CTAD" + b"\x00" * 7):
            self.assertLess(len(truncated), 12)
            with self.assertRaises(CtAdpcmError):
                parse(truncated)

    def test_bad_channel_count(self):
        with self.assertRaises(CtAdpcmError):
            parse(_header(3) + struct.pack("<I", 1) + b"\x00")

    def test_bad_reset_flag(self):
        with self.assertRaises(CtAdpcmError):
            parse(_header(1, reset=7) + struct.pack("<I", 1) + b"\x00")

    def test_nonzero_reserved(self):
        with self.assertRaises(CtAdpcmError):
            parse(_header(1, reserved=1) + struct.pack("<I", 1) + b"\x00")

    def test_zero_sample_rate(self):
        with self.assertRaises(CtAdpcmError):
            parse(_header(1, rate=0) + struct.pack("<I", 1) + b"\x00")

    def test_truncated_packet_length_prefix(self):
        good = _container(1, [b"\x12\x34"])
        with self.assertRaises(CtAdpcmError):
            parse(good[:-5])  # remove payload plus most of the u32 length

    def test_truncated_packet_payload(self):
        data = _header(1) + struct.pack("<I", 4) + b"\x01\x02"
        with self.assertRaises(CtAdpcmError):
            parse(data)

    def test_empty_packet(self):
        data = _header(1) + struct.pack("<I", 0)
        with self.assertRaises(CtAdpcmError):
            parse(data)

    def test_trailing_bytes_rejected(self):
        good = _container(1, [b"\x12\x34"])
        with self.assertRaises(CtAdpcmError):
            parse(good + b"\x00")

    def test_zero_packets_rejected(self):
        with self.assertRaises(CtAdpcmError):
            parse(_header(1, packets=0))

    def test_declared_packet_count_beyond_eof(self):
        # Header claims 3 packets but only one is present.
        data = _header(1, packets=3) + struct.pack("<I", 2) + b"\x01\x02"
        with self.assertRaises(CtAdpcmError):
            parse(data)


if __name__ == "__main__":
    unittest.main()
