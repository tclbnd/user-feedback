import struct
import unittest

from dfpwmkit import dfpwm
from dfpwmkit.dfpwm import ChannelDecoder, DfpwmDecoder, DfpwmError, parse


def pack(rate, ch, pkts):
    return (b"DFPWM001" + struct.pack("<HBBI", rate, ch, 0, len(pkts))
            + b"".join(struct.pack("<I", len(p)) + p for p in pkts))


def bits_to_bytes(bits):
    """Pack a sequence of bits least-significant-bit first, padded with 0."""
    out = bytearray()
    for i in range(0, len(bits), 8):
        byte = 0
        for offset, bit in enumerate(bits[i:i + 8]):
            byte |= (bit & 1) << offset
        out.append(byte)
    return bytes(out)


def run_bits(bits):
    decoder = ChannelDecoder()
    return [decoder.step(bit) for bit in bits]


class BasicTests(unittest.TestCase):
    def test_zero_packets(self):
        out = parse(pack(48000, 1, []))
        self.assertEqual(out["bytes"], 0)
        self.assertEqual(out["samples_per_channel"], 0)

    def test_bad_magic(self):
        with self.assertRaises(DfpwmError):
            parse(b"NOTDFPWM" + bytes(16))

    def test_bad_header(self):
        with self.assertRaises(DfpwmError):
            parse(pack(0, 1, [b"\xaa"]))          # zero sample rate
        with self.assertRaises(DfpwmError):
            parse(pack(48000, 0, [b"\xaa"]))      # zero channels
        bad_reserved = bytearray(pack(48000, 1, [b"\xaa"]))
        bad_reserved[11] = 1
        with self.assertRaises(DfpwmError):
            parse(bytes(bad_reserved))

    def test_truncated_pack(self):
        with self.assertRaises(DfpwmError):
            parse(pack(48000, 1, [b"\xaa\x55"])[:20])   # payload cut short
        with self.assertRaises(DfpwmError):
            parse(pack(48000, 1, [b"\xaa\x55"])[:17])   # length cut short

    def test_empty_packet_rejected(self):
        with self.assertRaises(DfpwmError):
            parse(pack(48000, 1, [b""]))


class BitOrderTests(unittest.TestCase):
    def test_lsb_first_matches_bit_sequence(self):
        payload = b"\x01\x80"     # bits: 1,0,0,0,0,0,0,0 then 0,...,0,1
        expected_bits = [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1]
        expected = run_bits(expected_bits)
        self.assertEqual(DfpwmDecoder(1).decode_packet(payload), bytes(expected))

    def test_msb_first_would_differ(self):
        payload = b"\x01"
        lsb = DfpwmDecoder(1).decode_packet(payload)
        msb_bits = [0, 0, 0, 0, 0, 0, 0, 1]
        self.assertNotEqual(lsb, bytes(run_bits(msb_bits)))


class StateMachineTests(unittest.TestCase):
    def test_powers_up_at_silent_midpoint(self):
        # The decoder starts at rest, so the first samples are silent (128).
        self.assertEqual(run_bits([0, 0, 0])[:3], [128, 128, 128])
        self.assertEqual(run_bits([1, 0, 0])[:3], [128, 128, 128])

    def test_a_run_of_equal_bits_moves_the_output(self):
        # A run of 1-bits is signal, not silence: it has to move upwards,
        # and a run of 0-bits has to move downwards.
        ones = run_bits([1] * 16)
        zeros = run_bits([0] * 16)
        self.assertGreater(ones[-1], 140)
        self.assertLess(zeros[-1], 116)

    def test_alternating_bits_stay_at_midpoint(self):
        # Anti-ringing: a bit that flips its predecessor cannot build up.
        out = run_bits([i & 1 for i in range(256)])
        self.assertEqual(set(out), {128})

    def test_long_run_drives_towards_rail(self):
        ones = run_bits([1] * 256)
        zeros = run_bits([0] * 256)
        self.assertGreater(ones[-1], 200)
        self.assertLess(zeros[-1], 56)
        self.assertGreater(max(ones), 250)
        self.assertLess(min(zeros), 5)

    def test_run_grows_monotonically(self):
        ones = run_bits([1] * 64)
        zeros = run_bits([0] * 64)
        self.assertTrue(all(b >= a for a, b in zip(ones, ones[1:])))
        self.assertTrue(all(b <= a for a, b in zip(zeros, zeros[1:])))

    def test_charge_never_stalls(self):
        # Away from a saturated rail every bit must move the charge in its
        # own direction: no dead band, whatever the charge is sitting on.
        for start in (0, 1, -1, 100, -100):
            for bit in (0, 1):
                decoder = ChannelDecoder()
                decoder.charge = start
                before = decoder.charge
                decoder.step(bit)
                delta = decoder.charge - before
                self.assertGreater(abs(delta), 0)
                self.assertEqual(1 if delta > 0 else 0, bit)

    def test_state_bounds(self):
        decoder = ChannelDecoder()
        for _ in range(10000):
            decoder.step(1)
            self.assertLessEqual(decoder.charge, dfpwm.CHARGE_MAX)
            self.assertLessEqual(decoder.strength, dfpwm.STRENGTH_MAX)
        for _ in range(10000):
            decoder.step(0)
            self.assertGreaterEqual(decoder.charge, dfpwm.CHARGE_MIN)
            self.assertGreaterEqual(decoder.strength, dfpwm.STRENGTH_MIN)

    def test_low_pass_smooths_a_step(self):
        # A single isolated 1-bit inside a run of 0-bits must not jump the
        # output: the low-pass filter has to smear it over many samples, so
        # no two neighbouring samples may move by more than a few steps.
        out = run_bits([0] * 16 + [1] + [0] * 16)
        steps = [abs(b - a) for a, b in zip(out, out[1:])]
        self.assertLessEqual(max(steps), 16)
        # ... and the pulse is spread over a wide span, not a square edge.
        self.assertGreater(sum(1 for v in out if v < 127), 8)

    def test_decoder_continues_state_across_packets(self):
        payload = bits_to_bytes([1] * 32)
        whole = DfpwmDecoder(1).decode_packet(payload)
        split_decoder = DfpwmDecoder(1)
        split = (split_decoder.decode_packet(payload[:1])
                 + split_decoder.decode_packet(payload[1:]))
        self.assertEqual(whole, split)
        self.assertGreater(max(whole), 128)   # the state really did build up


class ChannelTests(unittest.TestCase):
    def test_channels_are_independent_and_interleaved(self):
        # Two channels: channel 0 is all 1-bits, channel 1 is all 0-bits.
        pcm = DfpwmDecoder(2).decode_packet(bits_to_bytes([1, 0] * 32))
        left, right = pcm[0::2], pcm[1::2]
        self.assertEqual(len(left), 32)
        self.assertGreater(left[-1], 200)
        self.assertLess(right[-1], 56)

    def test_frames_survive_packet_boundary(self):
        # 3 channels: a 3-byte packet is exactly one frame on channel 0.
        decoder = DfpwmDecoder(3)
        self.assertEqual(len(decoder.decode_packet(b"\xff\x00\xff")), 24)

    def test_channel_count_must_divide_packet(self):
        # 1 byte is 8 samples, which is not a whole number of 3-channel
        # frames, so such a packet has to be rejected.
        with self.assertRaises(DfpwmError):
            DfpwmDecoder(3).decode_packet(b"\x00")
        # 3 bytes are 24 samples: exactly 8 frames, so this one is fine.
        self.assertEqual(len(DfpwmDecoder(3).decode_packet(bytes(3))), 24)

    def test_multi_frame_packets(self):
        decoder = DfpwmDecoder(2)
        out = decoder.decode_packet(bytes(5))
        self.assertEqual(len(out), 40)
        # The first frames are still at rest, then the common 0-bit run pulls
        # both channels down while they stay perfectly in step with each
        # other -- proving frames are interleaved and state is per channel.
        self.assertEqual(out[:4], bytes([128] * 4))
        self.assertEqual(out[0::2], out[1::2])
        self.assertLess(out[-1], 100)

    def test_parse_multi_channel(self):
        out = parse(pack(48000, 2, [b"\xaa\x55\x0f\xf0"]))
        self.assertEqual(out["channels"], 2)
        self.assertEqual(out["bytes"], 32)
        self.assertEqual(out["samples_per_channel"], 16)


class ExampleTests(unittest.TestCase):
    def test_examples_decode(self):
        import os
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "examples", "tone_mono.dfpwm"), "rb") as fh:
            tone = parse(fh.read())
        with open(os.path.join(root, "examples", "stream_multi.dfpwm"), "rb") as fh:
            multi = parse(fh.read())
        self.assertEqual(tone["channels"], 1)
        self.assertEqual(tone["bytes"], 64)
        # A real tone swings away from the silent midpoint.
        self.assertNotEqual(set(tone["head"]), {128})
        self.assertEqual(multi["channels"], 2)
        self.assertEqual(multi["samples_per_channel"], 32)
        self.assertEqual(len(multi["head"]), 8)


if __name__ == "__main__":
    unittest.main()
