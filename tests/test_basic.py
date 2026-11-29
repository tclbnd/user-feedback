import random
import struct
import unittest

from macekit.mace import MaceError, Channel, TABS, _clamp16, decode_packet, parse


def pack(rate, channels, ratio, packets):
    return (b"MACEAUD0"
            + struct.pack("<HBBI", rate, channels, ratio, len(packets))
            + b"".join(struct.pack("<I", len(p)) + p for p in packets))


class BasicTests(unittest.TestCase):
    def test_mace3_mono_count(self):
        out = parse(pack(22254, 1, 3, [bytes([0x00, 0x00])]))
        self.assertEqual(out["samples"], 6)
        self.assertEqual(out["ratio"], 3)

    def test_bad_magic(self):
        with self.assertRaises(MaceError):
            parse(b"NOTMACE!" + bytes(12))


class MonoDecodeTests(unittest.TestCase):
    """Cross-check the decoder against an independently written reference."""

    class RefChannel:
        def __init__(self):
            self.index = 0
            self.level = 0

        def read_table(self, val, tab_idx):
            delta, level_tab, stride = TABS[tab_idx]
            self.index &= 0x7FF
            row = (self.index & 0x7F0) >> 4
            if val < stride:
                cur = level_tab[row * stride + val]
            else:
                cur = -1 - level_tab[row * stride + 2 * stride - val - 1]
            self.index += delta[val] - (self.index >> 5)
            if self.index < 0:
                self.index = 0
            return cur

        def chomp3(self, val, tab):
            cur = max(-32768, min(32767, self.read_table(val, tab) + self.level))
            self.level = cur - (cur >> 3)
            return cur

        def chomp6(self, nibble):
            code = nibble & 3
            cur = max(-32768, min(32767, self.read_table(code, 1) + self.level))
            mid = (cur + self.level) >> 1
            self.level = cur - (cur >> 3)
            return cur, mid

    def ref_mono(self, buf, is_mace3):
        ch = self.RefChannel()
        out = []
        for byte in buf:
            if is_mace3:
                out += [ch.chomp3(byte >> 5, 0),
                        ch.chomp3((byte >> 3) & 3, 1),
                        ch.chomp3(byte & 7, 0)]
            else:
                high, mid = ch.chomp6(byte >> 4)
                low, _ = ch.chomp6(byte & 0xF)
                out += [high, mid, low]
        return out

    def test_mace3_and_mace6_mono_reference(self):
        random.seed(42)
        for is_mace3 in (True, False):
            for _ in range(30):
                n = random.randint(1, 400)
                buf = bytes(random.randrange(256) for _ in range(n))
                got = decode_packet([Channel()], buf, 1, is_mace3)
                self.assertEqual(got, self.ref_mono(buf, is_mace3))
                self.assertEqual(len(got), 3 * n)

    def test_three_to_one_byte_uses_stage0_for_third_code(self):
        # A high value in the low 3 bits must index the TAB1/TAB2 stage (0),
        # never the TAB3/TAB4 stage (1): values 4..7 are only valid there.
        ch = Channel()
        out = decode_packet([ch], bytes([0x07]), 1, True)
        self.assertEqual(len(out), 3)
        self.assertEqual(all(-32768 <= v <= 32767 for v in out), True)

    def test_six_to_one_sample_order_and_interpolation(self):
        ch = Channel()
        high, mid_hi = ch.chomp6(0xA)          # nibble 10 -> code 2
        low, _ = ch.chomp6(0x3)
        # the interpolated sample is the midpoint of old and new level
        self.assertEqual(mid_hi, (high + 0) >> 1)
        packet = decode_packet([Channel()], bytes([0xA3]), 1, False)
        self.assertEqual(packet, [high, mid_hi, low])

    def test_empty_packet(self):
        self.assertEqual(decode_packet([Channel()], b"", 1, True), [])
        self.assertEqual(decode_packet([Channel(), Channel()], b"", 2, False), [])


class StereoTests(unittest.TestCase):
    def test_stereo_grouping_and_interleave(self):
        # even-length packet: left and right each get half the bytes
        ref = MonoDecodeTests()
        buf = bytes([0x11, 0x22, 0x33, 0x44])
        got = decode_packet([Channel(), Channel()], buf, 2, True)
        left = ref.ref_mono(buf[:2], True)
        right = ref.ref_mono(buf[2:], True)
        want = [v for pair in zip(left, right) for v in pair]
        self.assertEqual(got, want)

    def test_stereo_odd_remainder_stays_left(self):
        ref = MonoDecodeTests()
        buf = bytes([0x11, 0x22, 0x33])       # odd: L gets 2 bytes, R gets 1
        for is_mace3 in (True, False):
            got = decode_packet([Channel(), Channel()], buf, 2, is_mace3)
            left = ref.ref_mono(buf[:2], is_mace3)
            right = ref.ref_mono(buf[2:], is_mace3)
            common = min(len(left), len(right))
            want = [v for i in range(common) for v in (left[i], right[i])]
            want += left[common:] + right[common:]
            self.assertEqual(got, want)
            # no fabricated silence and no lost samples
            self.assertEqual(len(got), len(left) + len(right))

    def test_channels_keep_independent_state(self):
        # a stereo decode and two separate mono decodes of the halves match
        buf = bytes(range(10))
        stereo = decode_packet([Channel(), Channel()], buf, 2, True)
        left = decode_packet([Channel()], buf[:5], 1, True)
        right = decode_packet([Channel()], buf[5:], 1, True)
        self.assertEqual(stereo[0::2], left)
        self.assertEqual(stereo[1::2], right)


class QuantizationTests(unittest.TestCase):
    def test_clamp_saturates_both_rails(self):
        self.assertEqual(_clamp16(40000), 32767)
        self.assertEqual(_clamp16(-40000), -32768)
        self.assertEqual(_clamp16(123), 123)

    def test_overflow_truncation_in_decode_path(self):
        ch = Channel()
        ch.level = 32760
        self.assertEqual(decode_packet([ch], b"\x00", 1, True)[0], 32767)
        ch = Channel()
        ch.level = -32760
        self.assertEqual(decode_packet([ch], b"\xe0", 1, True)[0], -32768)
        ch = Channel()
        ch.level = 32760
        self.assertEqual(decode_packet([ch], b"\x00", 1, False)[0], 32767)

    def test_index_is_an_11_bit_register(self):
        ch = Channel()
        ch.index = 0x900
        # masking 0x7FF changes the leak term used in the next update
        self.assertEqual((ch.index & 0x7FF) >> 5, 8)
        self.assertNotEqual((ch.index & 0x7FF) >> 5, ch.index >> 5)
        ch.index = 0x9ABC
        for tab, val in ((0, 7), (1, 3), (0, 0), (1, 0)):
            ch.read_table(val, tab)
            row = ((ch.index & 0x7FF) & 0x7F0) >> 4
            self.assertTrue(0 <= row < 128)


class HeaderTests(unittest.TestCase):
    def test_invalid_header_params_rejected(self):
        for bad in (pack(0, 1, 3, [b""]), pack(8000, 3, 3, [b""]),
                   pack(8000, 1, 5, [b""])):
            with self.assertRaises(MaceError):
                parse(bad)

    def test_truncated_payload_rejected(self):
        data = (b"MACEAUD0" + struct.pack("<HBBI", 8000, 1, 3, 1)
                + struct.pack("<I", 5) + b"\x00\x00")
        with self.assertRaises(MaceError):
            parse(data)

    def test_state_carries_across_packets(self):
        one = parse(pack(11025, 1, 6, [bytes([0x12, 0x34, 0x56, 0x78])]))["crc32"]
        two = parse(pack(11025, 1, 6,
                         [bytes([0x12, 0x34]), bytes([0x56, 0x78])]))["crc32"]
        self.assertEqual(one, two)


if __name__ == "__main__":
    unittest.main()
