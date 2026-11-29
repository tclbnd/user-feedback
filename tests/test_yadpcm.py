import pathlib
import struct
import unittest

from yadpcmkit import yadpcm
from yadpcmkit.yadpcm import YadpcmError, parse

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


def build(mode, channels, reset, sample_rate, packets):
    header = struct.pack("<4sBBBBHH", b"YADP", mode, channels, reset, 0, sample_rate, len(packets))
    body = b"".join(struct.pack("<I", len(p)) + p for p in packets)
    return header + body


def hdr(mode=0, channels=2, reset=0, reserved=0, sample_rate=22050, num_packets=1):
    return struct.pack("<4sBBBBHH", b"YADP", mode, channels, reset, reserved, sample_rate, num_packets)


class YamahaNibbleTests(unittest.TestCase):
    def test_low_nibble_then_high_nibble(self):
        state = [0, 0]
        self.assertEqual(yadpcm._yamaha_nibble(state, 0x01), 47)   # trunc(127*3/8)
        self.assertEqual(yadpcm._yamaha_nibble(state, 0x07), 285)  # 47 + trunc(127*15/8)
        self.assertEqual(state, [285, 304])                        # 127*614>>8

    def test_mono_byte_order(self):
        # Decoding must consume the low nibble first; swapping the order
        # produces 238 before 47.
        _, _, _, _, pcm = yadpcm.decode(build(0, 1, 0, 22050, [bytes([0x71])]))
        self.assertEqual(pcm, [47, 285])

    def test_negative_division_truncates_towards_zero(self):
        # -127 / 8 is -15 in C, not -16 as Python floor division would give.
        state = [0, 127]
        self.assertEqual(yadpcm._trunc_div8(-127), -15)
        self.assertEqual(yadpcm._yamaha_nibble(state, 0x08), -15)

    def test_step_clamped_to_127_and_24567(self):
        low = [0, 127]
        for _ in range(50):
            yadpcm._yamaha_nibble(low, 0x00)
            self.assertGreaterEqual(low[1], 127)
        high = [0, 127]
        for _ in range(200):
            yadpcm._yamaha_nibble(high, 0x07)
            self.assertLessEqual(high[1], 24567)
        self.assertEqual(high[1], 24567)

    def test_predictor_clipped_to_int16(self):
        state = [32760, 24567]
        for _ in range(20):
            yadpcm._yamaha_nibble(state, 0x07)
            self.assertLessEqual(state[0], 32767)
        state = [-32760, 24567]
        for _ in range(20):
            yadpcm._yamaha_nibble(state, 0x08)
            self.assertGreaterEqual(state[0], -32768)


class YamahaPacketTests(unittest.TestCase):
    def test_stereo_interleaves_low_ch0_high_ch1(self):
        _, ch, _, _, pcm = yadpcm.decode(build(0, 2, 0, 22050, [bytes([0x71, 0x00])]))
        self.assertEqual(ch, 2)
        self.assertEqual(pcm[:2], [47, 238])

    def test_stereo_channels_have_independent_state(self):
        _, _, _, _, pcm = yadpcm.decode(build(0, 2, 0, 22050, [bytes([0x10, 0x10])]))
        # low nibble 0 always for L; high nibble 1 always for R
        self.assertEqual(pcm[0::2], [15, 30])
        self.assertEqual(pcm[1::2], [47, 94])

    def test_state_continues_across_packets_by_default(self):
        _, _, _, _, joined = yadpcm.decode(build(0, 1, 0, 22050, [bytes([0x71, 0x23])]))
        _, _, _, _, split = yadpcm.decode(build(0, 1, 0, 22050, [bytes([0x71]), bytes([0x23])]))
        self.assertEqual(joined, split)

    def test_reset_per_packet_restarts_state(self):
        _, _, _, _, joined = yadpcm.decode(build(0, 1, 0, 22050, [bytes([0x71]), bytes([0x71])]))
        _, _, _, _, reset = yadpcm.decode(build(0, 1, 1, 22050, [bytes([0x71]), bytes([0x71])]))
        self.assertEqual(joined, [47, 285, 399, 910])
        self.assertEqual(reset, [47, 285, 47, 285])
        self.assertNotEqual(joined, reset)


class AicaNibbleTests(unittest.TestCase):
    def test_standard_ima_expansion(self):
        state = [0, 0]
        self.assertEqual(yadpcm._aica_nibble(state, 0x01), 2)   # (3*7)>>3
        self.assertEqual(yadpcm._aica_nibble(state, 0x07), 15)  # + (15*7)>>3
        self.assertEqual(state, [15, 8])

    def test_sign_bit(self):
        state = [0, 8]
        self.assertEqual(yadpcm._aica_nibble(state, 0x0F), -30)
        self.assertEqual(state, [-30, 16])

    def test_step_index_clamped(self):
        state = [0, 0]
        for _ in range(50):
            yadpcm._aica_nibble(state, 0x00)
        self.assertEqual(state[1], 0)
        state = [0, 0]
        for _ in range(100):
            yadpcm._aica_nibble(state, 0x07)
        self.assertEqual(state[1], 88)


class AicaPacketTests(unittest.TestCase):
    def test_stereo_planar_blocks(self):
        # Channel 0 plane = 71 00, channel 1 plane = 8f 00.
        _, ch, _, _, pcm = yadpcm.decode(build(1, 2, 0, 44100, [bytes.fromhex("71008f00")]))
        self.assertEqual(ch, 2)
        self.assertEqual(pcm, [2, -13, 15, -15, 17, -14, 18, -13])

    def test_four_channel_planar_blocks(self):
        pkt = bytes([0x11, 0x22, 0x33, 0x44])
        _, ch, _, _, pcm = yadpcm.decode(build(1, 4, 0, 44100, [pkt]))
        self.assertEqual(ch, 4)
        for c, byte in enumerate(pkt):
            state = [0, 0]
            expected = [yadpcm._aica_nibble(state, byte & 0xF),
                        yadpcm._aica_nibble(state, byte >> 4)]
            self.assertEqual(pcm[c::4], expected)

    def test_state_continues_across_packets(self):
        _, _, _, _, one = yadpcm.decode(build(1, 2, 0, 44100, [bytes.fromhex("71008f00")]))
        _, _, _, _, two = yadpcm.decode(build(1, 2, 0, 44100,
                                              [bytes.fromhex("718f"), bytes.fromhex("0000")]))
        self.assertEqual(one, two)

    def test_reset_per_packet(self):
        _, _, _, _, reset = yadpcm.decode(build(1, 2, 1, 44100,
                                               [bytes.fromhex("7100"), bytes.fromhex("7100")]))
        _, _, _, _, cont = yadpcm.decode(build(1, 2, 0, 44100,
                                              [bytes.fromhex("7100"), bytes.fromhex("7100")]))
        self.assertEqual(reset, [2, 0, 15, 0, 2, 0, 15, 0])
        self.assertNotEqual(reset, cont)


class HeaderValidationTests(unittest.TestCase):
    def test_bad_magic(self):
        with self.assertRaises(YadpcmError):
            parse(b"NOPE" + b"\x00" * 16)

    def test_short_header(self):
        with self.assertRaises(YadpcmError):
            parse(b"YADP\x00")

    def test_invalid_mode(self):
        with self.assertRaises(YadpcmError):
            parse(hdr(mode=2) + struct.pack("<I", 1) + b"\x00")

    def test_yamaha_channel_limit(self):
        with self.assertRaises(YadpcmError):
            parse(hdr(mode=0, channels=3) + struct.pack("<I", 1) + b"\x00")

    def test_aica_channel_limit(self):
        with self.assertRaises(YadpcmError):
            parse(hdr(mode=1, channels=5) + struct.pack("<I", 1) + b"\x00")

    def test_zero_channels(self):
        with self.assertRaises(YadpcmError):
            parse(hdr(mode=0, channels=0) + struct.pack("<I", 1) + b"\x00")

    def test_bad_reset_flag(self):
        with self.assertRaises(YadpcmError):
            parse(hdr(reset=2) + struct.pack("<I", 1) + b"\x00")

    def test_nonzero_reserved(self):
        with self.assertRaises(YadpcmError):
            parse(hdr(reserved=1) + struct.pack("<I", 1) + b"\x00")

    def test_zero_sample_rate(self):
        with self.assertRaises(YadpcmError):
            parse(hdr(sample_rate=0) + struct.pack("<I", 1) + b"\x00")

    def test_zero_packets_is_empty_stream(self):
        r = parse(hdr(num_packets=0))
        self.assertEqual(r["samples"], 0)
        self.assertEqual(r["packets"], 0)
        self.assertEqual(r["first_samples"], [])


class PacketValidationTests(unittest.TestCase):
    def test_truncated_packet_header(self):
        with self.assertRaises(YadpcmError):
            parse(hdr(num_packets=1) + b"\x01\x00")

    def test_empty_packet(self):
        with self.assertRaises(YadpcmError):
            parse(hdr(num_packets=1) + struct.pack("<I", 0))

    def test_truncated_payload(self):
        with self.assertRaises(YadpcmError):
            parse(hdr(num_packets=1) + struct.pack("<I", 4) + b"\x00\x01")

    def test_trailing_data(self):
        with self.assertRaises(YadpcmError):
            parse(hdr(num_packets=1) + struct.pack("<I", 1) + b"\x00\xff")

    def test_missing_packet(self):
        with self.assertRaises(YadpcmError):
            parse(hdr(num_packets=2) + struct.pack("<I", 1) + b"\x00")

    def test_unaligned_aica_packet(self):
        with self.assertRaises(YadpcmError):
            parse(build(1, 2, 0, 44100, [b"\x00\x01\x02"]))


class ExampleTests(unittest.TestCase):
    def test_yamaha_example(self):
        r = parse((EX / "yamaha_stereo.yadp").read_bytes())
        self.assertEqual(r["mode"], "yamaha")
        self.assertEqual(r["channels"], 2)
        self.assertEqual(r["sample_rate"], 22050)
        self.assertEqual(r["packets"], 2)
        self.assertEqual(r["samples"], 22)
        self.assertEqual(r["first_samples"], [47, 238, -191, 200, 75, 30, -368, 366])
        self.assertEqual(r["peak"], 32071)

    def test_aica_example(self):
        r = parse((EX / "aica_planar.yadp").read_bytes())
        self.assertEqual(r["mode"], "aica")
        self.assertEqual(r["channels"], 2)
        self.assertEqual(r["sample_rate"], 44100)
        self.assertEqual(r["packets"], 2)
        self.assertEqual(r["samples"], 20)
        self.assertEqual(r["first_samples"], [2, 0, 8, -4, 17, -15, 37, 6])
        self.assertEqual(r["peak"], 2500)

    def test_crc_and_duration(self):
        r = parse((EX / "yamaha_stereo.yadp").read_bytes())
        self.assertEqual(r["duration"], round(22 / 22050, 6))
        self.assertEqual(r["crc32"], "986d1d21")


if __name__ == "__main__":
    unittest.main()
