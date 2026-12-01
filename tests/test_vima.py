import struct
import unittest
from pathlib import Path

from vimakit.vima import (
    INDEX_TABLE,
    STEP_TABLE,
    VimaError,
    _BitReader,
    _bits_for_index,
    _decode_packet,
    parse,
)

EX_DIR = Path(__file__).resolve().parent.parent / "examples"


def container(sample_rate, channels, packets, flags=0):
    return b"VIMA0000" + struct.pack("<HBBI", sample_rate, channels, flags, len(packets)) \
        + b"".join(struct.pack("<I", len(p)) + p for p in packets)


class BitWriter:
    """Minimal MSB-first bit writer mirroring _BitReader."""

    def __init__(self):
        self.bits = ""

    def write(self, value, width):
        self.bits += f"{value & ((1 << width) - 1):0{width}b}"

    def bytes(self):
        pad = (-len(self.bits)) % 8
        self.bits += "0" * pad
        return bytes(int(self.bits[i:i + 8], 2) for i in range(0, len(self.bits), 8))


def encode_adpcm(predictor, step_index, values):
    """Re-encode a target sample sequence using the VIMA rules.

    Returns the bitstream payload for one channel plane.
    """
    bw = BitWriter()
    for target in values:
        width = _bits_for_index(step_index)
        step = STEP_TABLE[step_index]
        best = None
        for nibble in range(1 << width):
            if nibble == (1 << width) - 1:
                continue
            sign = nibble >> (width - 1)
            mag = nibble & ((1 << (width - 1)) - 1)
            delta = step >> 3
            for b in range(width - 1):
                if mag & (1 << b):
                    delta += step >> b
            cand = predictor - delta if sign else predictor + delta
            cand = max(-32768, min(32767, cand))
            err = abs(cand - target)
            if best is None or err < best[0]:
                best = (err, nibble, cand)
        _, nibble, cand = best
        bw.write(nibble, width)
        predictor = cand
        step_index = max(0, min(88, step_index + INDEX_TABLE[nibble & 0x0F]))
    return bw.bytes()


class TestBitReader(unittest.TestCase):
    def test_msb_order_and_spanning(self):
        br = _BitReader(b"\x6a")  # 0110 1010
        self.assertEqual(br.read(3), 0b011)
        self.assertEqual(br.read(5), 0b01010)

    def test_truncation_raises(self):
        br = _BitReader(b"\x00")
        with self.assertRaises(VimaError):
            br.read(9)


class TestWidthTable(unittest.TestCase):
    def test_boundaries(self):
        self.assertEqual(_bits_for_index(0), 2)
        self.assertEqual(_bits_for_index(12), 2)
        self.assertEqual(_bits_for_index(13), 3)
        self.assertEqual(_bits_for_index(27), 3)
        self.assertEqual(_bits_for_index(28), 4)
        self.assertEqual(_bits_for_index(40), 4)
        self.assertEqual(_bits_for_index(41), 5)
        self.assertEqual(_bits_for_index(53), 5)
        self.assertEqual(_bits_for_index(54), 6)
        self.assertEqual(_bits_for_index(66), 6)
        self.assertEqual(_bits_for_index(67), 7)
        self.assertEqual(_bits_for_index(77), 7)
        self.assertEqual(_bits_for_index(78), 8)
        self.assertEqual(_bits_for_index(88), 8)


class TestMonoDecoding(unittest.TestCase):
    def test_example_file(self):
        res = parse((EX_DIR / "vima_mono.vima").read_bytes())
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["sample_rate"], 22050)
        self.assertEqual(res["packets"], 1)
        self.assertEqual(res["samples"], 29)
        self.assertEqual(len(res["first_samples"]), 8)
        self.assertEqual(res["first_samples"][0], 250)
        self.assertLessEqual(res["peak"], 32768)
        self.assertEqual(len(res["crc32"]), 8)

    def test_constant_signal_uses_zero_nibbles(self):
        # Every zero nibble means "add minimum delta"; idx stays 0, width 2.
        payload = encode_adpcm(1000, 0, [1000] * 4)
        pkt = struct.pack(">I", 5) + b"\x20" + struct.pack(">h", 1000) + payload
        out = _decode_packet(pkt, 1)
        self.assertEqual(len(out), 5)
        self.assertEqual(out[0], 1000)
        # delta at idx 0: step>>3 = 0, so constant predictor is reproduced.
        self.assertEqual(out, [1000] * 5)

    def test_escape_direct_sample(self):
        bw = BitWriter()
        bw.write(0b11, 2)  # escape at width 2
        bw.write(-12345 & 0xFFFF, 16)
        pkt = struct.pack(">I", 2) + b"\x20" + struct.pack(">h", 100) + bw.bytes()
        out = _decode_packet(pkt, 1)
        self.assertEqual(out, [100, -12345])

    def test_escape_does_not_change_step_index(self):
        # escape followed by a normal width-2 nibble proves idx remained 0.
        bw = BitWriter()
        bw.write(0b11, 2)
        bw.write(500 & 0xFFFF, 16)
        bw.write(0b00, 2)
        pkt = struct.pack(">I", 3) + b"\x20" + struct.pack(">h", 100) + bw.bytes()
        out = _decode_packet(pkt, 1)
        self.assertEqual(out[1], 500)
        # width-2 zero nibble with idx 0 -> step 7, delta 7>>3 = 0
        self.assertEqual(out[2], 500)

    def test_step_index_widening_narrows_again(self):
        # High-magnitude nibbles raise the step index (wider codes); minimal
        # ones walk it back down.  A stereo packet lets us seed index 24.
        predictor, idx = 0, 24
        expected_l = [0]
        bw = BitWriter()

        def feed_ch0(nibble, width):
            nonlocal predictor, idx
            self.assertEqual(_bits_for_index(idx), width)
            bw.write(nibble, width)
            sign = nibble >> (width - 1)
            mag = nibble & ((1 << (width - 1)) - 1)
            step = STEP_TABLE[idx]
            delta = step >> 3
            for b in range(width - 1):
                if mag & (1 << b):
                    delta += step >> b
            predictor = max(-32768, min(32767, predictor + (-delta if sign else delta)))
            idx = max(0, min(88, idx + INDEX_TABLE[nibble & 0xF]))
            expected_l.append(predictor)

        # ch1 stays at idx 0 with a zero width-2 nibble each frame.
        def feed_ch1_zero():
            bw.write(0b00, 2)

        # idx 24 -> width 3; nibble 6 selects INDEX_TABLE[6] = +6 -> 30 (width 4).
        feed_ch0(0b110, 3)
        feed_ch1_zero()
        self.assertEqual(_bits_for_index(idx), 4)
        # Two zero-magnitude width-4 nibbles (each -1) walk 30 -> 29 -> 28,
        # and one more at width 4 crosses back into the width-3 band.
        feed_ch0(0b0000, 4)
        feed_ch1_zero()
        self.assertEqual(idx, 29)
        self.assertEqual(_bits_for_index(idx), 4)
        feed_ch0(0b0000, 4)
        feed_ch1_zero()
        self.assertEqual(idx, 28)
        self.assertEqual(_bits_for_index(idx), 4)
        feed_ch0(0b0000, 4)
        feed_ch1_zero()
        self.assertEqual(idx, 27)
        self.assertEqual(_bits_for_index(idx), 3)

        pkt = (struct.pack(">I", 5) + b"\xd7"
               + struct.pack(">h", 0) + bytes([24])
               + struct.pack(">h", 0) + bytes([0]) + bw.bytes())
        out = _decode_packet(pkt, 2)
        self.assertEqual(out[0::2], expected_l)

    def test_extended_header_count(self):
        bw = BitWriter()
        bw.write(0b00, 2)
        pkt = (b"\xFF\xFF\xFF\xFF" + b"\x00\x00\x00\x00"
               + struct.pack(">I", 2) + b"\x20" + struct.pack(">h", 100) + bw.bytes())
        self.assertEqual(_decode_packet(pkt, 1), [100, 100])

    def test_zero_sample_packet(self):
        pkt = struct.pack(">I", 0) + b"\x20" + struct.pack(">h", 100)
        self.assertEqual(_decode_packet(pkt, 1), [])

    def test_single_sample_needs_no_payload(self):
        pkt = struct.pack(">I", 1) + b"\x20" + struct.pack(">h", -42)
        self.assertEqual(_decode_packet(pkt, 1), [-42])

    def test_escape_signed_boundaries(self):
        bw = BitWriter()
        for value in (32767, -32768, 0):
            bw.write(0b11, 2)
            bw.write(value & 0xFFFF, 16)
        pkt = struct.pack(">I", 4) + b"\x20" + struct.pack(">h", 7) + bw.bytes()
        self.assertEqual(_decode_packet(pkt, 1), [7, 32767, -32768, 0])

    def test_bit_padding_inside_packet_is_tolerated(self):
        # The shipped mono packet carries two whole alignment-padding bytes.
        data = (EX_DIR / "vima_mono.vima").read_bytes()
        pkt_size = struct.unpack_from("<I", data, 16)[0]
        pkt = data[20:20 + pkt_size]
        self.assertGreater(pkt_size - 7, 0)
        self.assertEqual(len(_decode_packet(pkt, 1)), 29)


class TestStereoDecoding(unittest.TestCase):
    def test_example_file(self):
        res = parse((EX_DIR / "vima_stereo.vima").read_bytes())
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["sample_rate"], 44100)
        self.assertEqual(res["samples"], 12)
        self.assertEqual(res["first_samples"][:2], [1024, -2048])
        self.assertEqual(len(res["crc32"]), 8)

    def test_interleaved_planar_bitstream(self):
        # Two channels sharing one bitstream, read L,R,L,R per sample.
        bw = BitWriter()
        # sample 1: ch0 nibble 01 (positive, mag 1), ch1 nibble 10 (negative, mag 0)
        bw.write(0b01, 2)
        bw.write(0b10, 2)
        # sample 2: ch0 00, ch1 00 (zero magnitude, sign 0 -> no change)
        bw.write(0b00, 2)
        bw.write(0b00, 2)
        pkt = (struct.pack(">I", 3) + b"\xd7"
               + struct.pack(">h", 100) + bytes([0])
               + struct.pack(">h", -100) + bytes([0]) + bw.bytes())
        out = _decode_packet(pkt, 2)
        # 3 frames * 2 channels, strictly interleaved L/R L/R
        self.assertEqual(len(out), 6)
        self.assertEqual(out[0], 100)
        self.assertEqual(out[1], -100)
        # ch0 positive delta (step 7: 7>>3 + 7 = 7); ch1 negative, zero mag (0)
        self.assertEqual(out[2], 107)
        self.assertEqual(out[3], -100)
        # zero nibbles keep both predictors constant
        self.assertEqual(out[4], 107)
        self.assertEqual(out[5], -100)
        self.assertEqual(out[0::2], [100, 107, 107])
        self.assertEqual(out[1::2], [-100, -100, -100])

    def test_stereo_escape_per_channel(self):
        bw = BitWriter()
        bw.write(0b11, 2)          # ch0 escape
        bw.write(1234 & 0xFFFF, 16)
        bw.write(0b11, 2)          # ch1 escape
        bw.write(-4321 & 0xFFFF, 16)
        pkt = (struct.pack(">I", 2) + b"\xd7"
               + struct.pack(">h", 10) + bytes([0])
               + struct.pack(">h", 20) + bytes([0]) + bw.bytes())
        out = _decode_packet(pkt, 2)
        self.assertEqual(out, [10, 20, 1234, -4321])

    def test_initial_step_index_is_used(self):
        # index 58 selects width 6; build one 6-bit code then verify the
        # decoder interprets it as six bits rather than three 2-bit codes.
        nibble = 0b011001  # 25: positive (sign 0), magnitude 0b11001 = 25
        bw = BitWriter()
        bw.write(nibble, 6)
        bw.write(0b00, 2)      # ch1 stays at idx 0 width 2
        pkt = (struct.pack(">I", 2) + b"\xd7"
               + struct.pack(">h", 1024) + bytes([58])
               + struct.pack(">h", 0) + bytes([0]) + bw.bytes())
        step = STEP_TABLE[58]
        width = 6
        mag = nibble & ((1 << (width - 1)) - 1)
        delta = step >> 3
        for b in range(width - 1):
            if mag & (1 << b):
                delta += step >> b
        out = _decode_packet(pkt, 2)
        self.assertEqual(out[2], 1024 + delta)
        # ch1 zero nibble at idx 0 leaves its predictor untouched
        self.assertEqual(out[3], 0)

    def test_out_of_range_initial_index_is_clamped(self):
        # A stored index above 88 (the reference stereo stream uses 91) must
        # be clamped to the table end instead of indexing out of range.
        bw = BitWriter()
        bw.write(0b00, 2)                # ch0 at idx 0, width 2
        bw.write(0b00000000, 8)          # ch1 clamped to idx 88, width 8
        pkt = (struct.pack(">I", 2) + b"\xd7"
               + struct.pack(">h", 1) + bytes([0])
               + struct.pack(">h", 2) + bytes([91]) + bw.bytes())
        out = _decode_packet(pkt, 2)
        self.assertEqual(out[:2], [1, 2])
        self.assertEqual(len(out), 4)
        # ch1 zero-magnitude code at idx 88 adds step>>3
        self.assertEqual(out[3], 2 + STEP_TABLE[88] // 8)

    def test_predictor_saturation(self):
        # Seed ch0 at index 88 (width 8); large positive codes must clamp at
        # 32767.  nibble 0x7F keeps the index pinned (INDEX_TABLE[15] = +8).
        predictor, idx = 30000, 88
        bw = BitWriter()
        expected_l = [30000]
        for _ in range(6):
            width = _bits_for_index(idx)
            nibble = 0x7F
            self.assertNotEqual(nibble, (1 << width) - 1)
            bw.write(nibble, width)
            bw.write(0b00, 2)  # ch1 idle frame
            step = STEP_TABLE[idx]
            delta = step >> 3
            for b in range(width - 1):
                if nibble & (1 << b):
                    delta += step >> b
            predictor = min(32767, predictor + delta)
            expected_l.append(predictor)
            idx = min(88, idx + INDEX_TABLE[nibble & 0xF])
        pkt = (struct.pack(">I", 7) + b"\xd7"
               + struct.pack(">h", 30000) + bytes([88])
               + struct.pack(">h", 0) + bytes([0]) + bw.bytes())
        out = _decode_packet(pkt, 2)
        self.assertTrue(all(-32768 <= s <= 32767 for s in out))
        self.assertEqual(out[0::2], expected_l)
        self.assertEqual(max(out[0::2]), 32767)


class TestHeaderAndContainerValidation(unittest.TestCase):
    def test_reject_bad_magic(self):
        with self.assertRaises(VimaError):
            parse(b"BADMAGIC" + b"\x00" * 16)

    def test_reject_short_header(self):
        with self.assertRaises(VimaError):
            parse(b"VIMA0000" + b"\x00" * 4)

    def test_reject_zero_sample_rate(self):
        data = container(0, 1, [struct.pack(">I", 1) + b"\x20\x00d"])
        with self.assertRaises(VimaError):
            parse(data)

    def test_reject_bad_channel_count(self):
        data = container(8000, 3, [b"\x20\x00d"])
        with self.assertRaises(VimaError):
            parse(data)

    def test_reject_nonzero_flags(self):
        data = container(8000, 1, [struct.pack(">I", 1) + b"\x20\x00d"], flags=1)
        with self.assertRaises(VimaError):
            parse(data)

    def test_reject_non_bytes(self):
        with self.assertRaises(VimaError):
            parse("VIMA0000")

    def test_packet_channel_mismatch_stereo_in_mono(self):
        pkt = (struct.pack(">I", 1) + b"\xd7"
               + struct.pack(">h", 1) + b"\x00" + struct.pack(">h", 2) + b"\x00")
        with self.assertRaises(VimaError):
            _decode_packet(pkt, 1)

    def test_packet_channel_mismatch_mono_in_stereo(self):
        pkt = struct.pack(">I", 1) + b"\x20" + struct.pack(">h", 1)
        with self.assertRaises(VimaError):
            _decode_packet(pkt, 2)

    def test_truncated_packet_header(self):
        with self.assertRaises(VimaError):
            _decode_packet(b"\x00\x00", 1)

    def test_truncated_stereo_header(self):
        pkt = struct.pack(">I", 4) + b"\xd7" + struct.pack(">h", 1) + b"\x00"
        with self.assertRaises(VimaError):
            _decode_packet(pkt, 2)

    def test_truncated_extended_header(self):
        pkt = b"\xFF\xFF\xFF\xFF" + b"\x00\x00"
        with self.assertRaises(VimaError):
            _decode_packet(pkt, 1)

    def test_truncated_bitstream(self):
        # Declare 8 samples but supply only one byte (eight 2-bit codes cover
        # at most four samples after the seeded predictor), so reading runs
        # past the end of the packet.
        pkt = struct.pack(">I", 8) + b"\x20" + struct.pack(">h", 0) + b"\x00"
        with self.assertRaises(VimaError):
            _decode_packet(pkt, 1)

    def test_truncated_escape_payload(self):
        bw = BitWriter()
        bw.write(0b11, 2)
        bw.write(0x7F, 8)  # only 8 of the required 16 direct bits
        pkt = struct.pack(">I", 2) + b"\x20" + struct.pack(">h", 0) + bw.bytes()
        with self.assertRaises(VimaError):
            _decode_packet(pkt, 1)

    def test_container_truncated_packet_size(self):
        data = b"VIMA0000" + struct.pack("<HBBI", 8000, 1, 0, 1) + b"\x00\x10"
        with self.assertRaises(VimaError):
            parse(data)

    def test_container_truncated_packet_payload(self):
        data = b"VIMA0000" + struct.pack("<HBBI", 8000, 1, 0, 1) + struct.pack("<I", 20) + b"\x00" * 4
        with self.assertRaises(VimaError):
            parse(data)

    def test_container_zero_packet_size_rejected(self):
        data = b"VIMA0000" + struct.pack("<HBBI", 8000, 1, 0, 1) + struct.pack("<I", 0)
        with self.assertRaises(VimaError):
            parse(data)

    def test_empty_packet_with_trailing_byte_rejected(self):
        pkt = struct.pack(">I", 0) + b"\x20" + struct.pack(">h", 1) + b"\x00"
        with self.assertRaises(VimaError):
            _decode_packet(pkt, 1)

    def test_container_trailing_bytes_rejected(self):
        pkt = struct.pack(">I", 1) + b"\x20" + struct.pack(">h", 1)
        data = container(8000, 1, [pkt]) + b"\xDE\xAD"
        with self.assertRaises(VimaError):
            parse(data)

    def test_empty_zero_packet_count(self):
        res = parse(container(8000, 1, []))
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["crc32"], "00000000")

    def test_multiple_packets_concatenate(self):
        p1 = struct.pack(">I", 1) + b"\x20" + struct.pack(">h", 10)
        p2 = struct.pack(">I", 1) + b"\x20" + struct.pack(">h", 20)
        res = parse(container(8000, 1, [p1, p2]))
        self.assertEqual(res["packets"], 2)
        self.assertEqual(res["samples"], 2)
        self.assertEqual(res["first_samples"], [10, 20])

    def test_crc_and_peak_fields(self):
        pkt = struct.pack(">I", 1) + b"\x20" + struct.pack(">h", -30000)
        res = parse(container(8000, 1, [pkt]))
        self.assertEqual(res["peak"], 30000)
        import zlib
        expect = f"{zlib.crc32(struct.pack('<h', -30000)) & 0xFFFFFFFF:08x}"
        self.assertEqual(res["crc32"], expect)
        self.assertEqual(res["duration"], round(1 / 8000, 6))


if __name__ == "__main__":
    unittest.main()

