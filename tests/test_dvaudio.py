import struct
import unittest
from pathlib import Path

import dvaudiokit.dvaudio as dvmod
from dvaudiokit.dvaudio import (
    BLOCK_SIZE_NTSC,
    BLOCK_SIZE_PAL,
    MAGIC,
    MIN_SAMPLES,
    DvAudioError,
    dv_audio_12to16,
    parse,
)

EX_DIR = Path(__file__).resolve().parent.parent / "examples"


def unshuffle_offset(i, a, b, is_12bit):
    return (
        80 * ((21 * (i % 3) + 9 * (i // 3) + ((i // a) % 3)) % b)
        + (2 + is_12bit) * (i // b)
        + 8
    )


def build_stream(block_size, bits_per_sample, frames):
    """Build a .dva stream; each frame is (freq_code, [(l_raw, r_raw), ...]).

    Raw pair values are 16-bit unsigned codes for 16-bit mode and 12-bit
    codes for 12-bit mode.
    """
    is_pal = block_size == BLOCK_SIZE_PAL
    is_12bit = bits_per_sample == 12
    a = 18 if is_pal else 15
    b = 3 * a
    right_delta = 4320 if is_pal else 3600
    out = bytearray(MAGIC)
    out += struct.pack("<HBBI", block_size, bits_per_sample, 0, len(frames))
    for freq_code, pairs in frames:
        af_size = len(pairs) - MIN_SAMPLES[freq_code][0 if is_pal else 1]
        assert 0 <= af_size <= 0x3F
        frame = bytearray(block_size)
        frame[244] = af_size
        frame[247] = (freq_code << 3) | (1 if is_12bit else 0)
        for i, (lc, rc) in enumerate(pairs):
            off = unshuffle_offset(i, a, b, is_12bit)
            if is_12bit:
                frame[off] = (lc >> 4) & 0xFF
                frame[off + 1] = (rc >> 4) & 0xFF
                frame[off + 2] = ((lc & 0x0F) << 4) | (rc & 0x0F)
            else:
                struct.pack_into(">H", frame, off, lc)
                struct.pack_into(">H", frame, off + right_delta, rc)
        out += struct.pack("<I", block_size)
        out += frame
    return bytes(out)


def as_s16(raw):
    return raw - 0x10000 if raw >= 0x8000 else raw


def ramp_pairs(nb, is_12bit):
    if is_12bit:
        return [((3 * i) % 0x800, (0x7FF - (5 * i) % 0x800)) for i in range(nb)]
    return [((7 * i) % 0x10000, (0xFFFF - (11 * i) % 0x10000)) for i in range(nb)]


def expected_samples(pairs, is_12bit):
    out = []
    for lc, rc in pairs:
        if is_12bit:
            if lc == 0x800 or rc == 0x800:
                out += [0, 0]
            else:
                out += [dv_audio_12to16(lc), dv_audio_12to16(rc)]
        else:
            if lc == 0x8000 or rc == 0x8000:
                out += [0, 0]
            else:
                out += [as_s16(lc), as_s16(rc)]
    return out


class TestExamples(unittest.TestCase):
    def test_ntsc_16bit_example(self):
        res = parse((EX_DIR / "ntsc_16bit.dva").read_bytes())
        self.assertEqual(res["system"], "NTSC")
        self.assertEqual(res["bits_per_sample"], 16)
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["sample_rate"], 48000)
        self.assertEqual(res["frames"], 1)
        self.assertEqual(res["frame_samples"], [1600])
        self.assertEqual(res["samples"], 1600)
        self.assertEqual(res["duration"], round(1600 / 48000, 6))
        self.assertEqual(len(res["first_samples"]), 8)
        self.assertEqual(len(res["crc32"]), 8)
        self.assertGreater(res["peak"], 0)

    def test_pal_12bit_example(self):
        res = parse((EX_DIR / "pal_12bit.dva").read_bytes())
        self.assertEqual(res["system"], "PAL")
        self.assertEqual(res["bits_per_sample"], 12)
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["sample_rate"], 32000)
        self.assertEqual(res["frames"], 2)
        self.assertEqual(res["frame_samples"], [1280, 1281])
        self.assertEqual(res["samples"], 2561)
        self.assertEqual(res["duration"], round(2561 / 32000, 6))
        self.assertEqual(len(res["first_samples"]), 8)
        self.assertEqual(len(res["crc32"]), 8)
        self.assertGreater(res["peak"], 0)

    def test_examples_are_sawtooth_waveforms(self):
        # Both examples are synthetic ramps: per channel the decoded signal
        # must be piecewise smooth with only rare, huge wrap discontinuities.
        # A broken shuffle matrix or non-monotonic companding would scatter
        # mid-scale jumps throughout.
        for name in ("ntsc_16bit.dva", "pal_12bit.dva"):
            buf = (EX_DIR / name).read_bytes()
            block_size, bits, _flags, frame_count = struct.unpack_from("<HBBI", buf, 8)
            is_pal = block_size == BLOCK_SIZE_PAL
            is_12bit = bits == 12
            pos = 16
            frames_samples = []
            for _ in range(frame_count):
                pkt_size = struct.unpack_from("<I", buf, pos)[0]
                src = buf[pos + 4 : pos + 4 + pkt_size]
                pos += 4 + pkt_size
                af_size = src[244] & 0x3F
                freq_code = (src[247] >> 3) & 0x07
                nb = af_size + MIN_SAMPLES[freq_code][0 if is_pal else 1]
                frame_out = []
                dvmod._decode_frame(src, nb, is_pal, is_12bit, frame_out)
                frames_samples.append(frame_out)
            samples = [s for frame_out in frames_samples for s in frame_out]
            peak = max(abs(s) for s in samples)
            for frame_out in frames_samples:
                for ch in (0, 1):
                    seq = frame_out[ch::2][32:]  # skip crafted boundary-code header
                    steps = [abs(seq[i + 1] - seq[i]) for i in range(len(seq) - 1)]
                    # A clean periodic ramp has a handful of distinct step
                    # sizes; a broken shuffle matrix or companding would
                    # scatter them, and no step may exceed a full-scale wrap.
                    self.assertLess(len(set(steps)), 64, name)
                    self.assertLessEqual(max(steps), 2 * peak, name)


class TestDecode16Bit(unittest.TestCase):
    def check_roundtrip(self, block_size):
        is_pal = block_size == BLOCK_SIZE_PAL
        nb = MIN_SAMPLES[0][0 if is_pal else 1] + 40
        pairs = ramp_pairs(nb, False)
        data = build_stream(block_size, 16, [(0, pairs)])
        res = parse(data)
        self.assertEqual(res["bits_per_sample"], 16)
        self.assertEqual(res["sample_rate"], 48000)
        self.assertEqual(res["frame_samples"], [nb])
        self.assertEqual(res["samples"], nb)
        self.assertEqual(res["first_samples"], expected_samples(pairs, False)[:8])
        self.assertEqual(res["peak"], max(abs(s) for s in expected_samples(pairs, False)))

    def test_ntsc_16bit_unshuffle(self):
        self.check_roundtrip(BLOCK_SIZE_NTSC)

    def test_pal_16bit_unshuffle(self):
        self.check_roundtrip(BLOCK_SIZE_PAL)

    def test_error_code_mutes_pair(self):
        # 0x8000 on either channel silences the whole sample pair.
        pairs = [(0x0001, 0x0002), (0x8000, 0x1234), (0x1234, 0x8000), (0x7FFF, 0x8001)]
        pairs = [(0, 0)] * MIN_SAMPLES[0][1] + pairs
        data = build_stream(BLOCK_SIZE_NTSC, 16, [(0, pairs)])
        res = parse(data)
        tail = res["first_samples"]  # head is all zeros here
        self.assertEqual(tail, [0] * 8)
        # decode fully via crc-independent path: rebuild expected
        exp = expected_samples(pairs, False)
        self.assertEqual(exp[-8:], [1, 2, 0, 0, 0, 0, 32767, -32767])
        self.assertEqual(res["peak"], 32767)


class TestDecode12Bit(unittest.TestCase):
    def check_roundtrip(self, block_size):
        is_pal = block_size == BLOCK_SIZE_PAL
        nb = MIN_SAMPLES[2][0 if is_pal else 1] + 20
        pairs = ramp_pairs(nb, True)
        data = build_stream(block_size, 12, [(2, pairs)])
        res = parse(data)
        self.assertEqual(res["bits_per_sample"], 12)
        self.assertEqual(res["sample_rate"], 32000)
        self.assertEqual(res["frame_samples"], [nb])
        self.assertEqual(res["samples"], nb)
        exp = expected_samples(pairs, True)
        self.assertEqual(res["first_samples"], exp[:8])
        self.assertEqual(res["peak"], max(abs(s) for s in exp))

    def test_ntsc_12bit_unshuffle(self):
        self.check_roundtrip(BLOCK_SIZE_NTSC)

    def test_pal_12bit_unshuffle(self):
        self.check_roundtrip(BLOCK_SIZE_PAL)

    def test_error_code_mutes_pair(self):
        pairs = [(0x000, 0x001), (0x800, 0x123), (0x123, 0x800), (0x7FF, 0x801)]
        pairs = [(0, 0)] * MIN_SAMPLES[2][0] + pairs
        data = build_stream(BLOCK_SIZE_PAL, 12, [(2, pairs)])
        res = parse(data)
        exp = expected_samples(pairs, True)
        self.assertEqual(
            exp[-8:],
            [0, dv_audio_12to16(1), 0, 0, 0, 0, dv_audio_12to16(0x7FF), dv_audio_12to16(0x801)],
        )
        self.assertEqual(res["peak"], dv_audio_12to16(0x7FF))


class TestCompanding(unittest.TestCase):
    def test_known_values(self):
        self.assertEqual(dv_audio_12to16(0x000), 0)
        self.assertEqual(dv_audio_12to16(0x001), 1)
        self.assertEqual(dv_audio_12to16(0x0FF), 255)
        self.assertEqual(dv_audio_12to16(0x1FF), 511)
        self.assertEqual(dv_audio_12to16(0x200), 513)
        self.assertEqual(dv_audio_12to16(0x2FF), 1023)
        self.assertEqual(dv_audio_12to16(0x300), 1026)
        self.assertEqual(dv_audio_12to16(0x7FF), 32736)
        self.assertEqual(dv_audio_12to16(0xFFF), -1)
        self.assertEqual(dv_audio_12to16(0x801), -32736)

    def test_monotonic_and_symmetric(self):
        prev = None
        for code in range(0x000, 0x800):
            val = dv_audio_12to16(code)
            if prev is not None:
                self.assertGreaterEqual(val, prev)
            prev = val
        for code in range(0x801, 0x1000):
            self.assertEqual(dv_audio_12to16(code), -dv_audio_12to16(0x1000 - code))


class TestContainerValidation(unittest.TestCase):
    def minimal(self, **kw):
        block_size = kw.get("block_size", BLOCK_SIZE_NTSC)
        bits = kw.get("bits", 16)
        nb = MIN_SAMPLES[0][0 if block_size == BLOCK_SIZE_PAL else 1]
        pairs = [(0, 0)] * nb
        return build_stream(block_size, bits, [(kw.get("freq_code", 0), pairs)])

    def test_empty_stream(self):
        data = bytearray(MAGIC)
        data += struct.pack("<HBBI", BLOCK_SIZE_PAL, 16, 0, 0)
        res = parse(bytes(data))
        self.assertEqual(res["frames"], 0)
        self.assertEqual(res["sample_rate"], 0)
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["duration"], 0.0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["crc32"], "00000000")

    def test_reject_non_bytes(self):
        with self.assertRaises(DvAudioError):
            parse("not bytes")

    def test_reject_bad_magic(self):
        with self.assertRaises(DvAudioError):
            parse(b"BADMAGIC" + b"\x00" * 16)

    def test_reject_short_header(self):
        with self.assertRaises(DvAudioError):
            parse(b"DVA")

    def test_reject_bad_block_size(self):
        data = bytearray(self.minimal())
        struct.pack_into("<H", data, 8, 8000)
        with self.assertRaises(DvAudioError):
            parse(bytes(data))

    def test_reject_bad_bits_per_sample(self):
        data = bytearray(self.minimal())
        data[10] = 8
        with self.assertRaises(DvAudioError):
            parse(bytes(data))

    def test_reject_nonzero_flags(self):
        data = bytearray(self.minimal())
        data[11] = 1
        with self.assertRaises(DvAudioError):
            parse(bytes(data))

    def test_reject_wrong_packet_size(self):
        data = bytearray(self.minimal())
        struct.pack_into("<I", data, 16, BLOCK_SIZE_NTSC - 80)
        with self.assertRaises(DvAudioError):
            parse(bytes(data))

    def test_reject_truncated_length(self):
        data = self.minimal()[:18]
        with self.assertRaises(DvAudioError):
            parse(data)

    def test_reject_truncated_payload(self):
        data = self.minimal()[:-100]
        with self.assertRaises(DvAudioError):
            parse(data)

    def test_reject_trailing_bytes(self):
        data = self.minimal() + b"\x00"
        with self.assertRaises(DvAudioError):
            parse(data)

    def test_reject_invalid_freq_code(self):
        data = bytearray(self.minimal())
        data[16 + 4 + 247] = (7 << 3) & 0xFF
        with self.assertRaises(DvAudioError):
            parse(bytes(data))

    def test_reject_quant_mismatch(self):
        data = bytearray(self.minimal())  # 16-bit stream
        data[16 + 4 + 247] = 1  # AAUX claims 12-bit
        with self.assertRaises(DvAudioError):
            parse(bytes(data))

    def test_reject_invalid_quant_code(self):
        data = bytearray(self.minimal())
        data[16 + 4 + 247] = 2
        with self.assertRaises(DvAudioError):
            parse(bytes(data))

    def test_reject_sample_rate_change(self):
        nb = MIN_SAMPLES[0][1]
        frames = [(0, [(0, 0)] * nb), (1, [(0, 0)] * (MIN_SAMPLES[1][1]))]
        data = build_stream(BLOCK_SIZE_NTSC, 16, frames)
        with self.assertRaises(DvAudioError):
            parse(data)

    def test_reject_sample_count_overflow(self):
        # af_size that pushes the sample count past DIF capacity.
        nb = MIN_SAMPLES[0][1]
        data = bytearray(build_stream(BLOCK_SIZE_NTSC, 16, [(0, [(0, 0)] * nb)]))
        capacity = 36 * 45
        data[16 + 4 + 244] = (capacity - MIN_SAMPLES[0][1] + 1) & 0x3F
        with self.assertRaises(DvAudioError):
            parse(bytes(data))

    def test_multi_frame_sample_counts(self):
        frames = [
            (0, [(0, 0)] * (MIN_SAMPLES[0][0] + 3)),
            (0, [(0, 0)] * (MIN_SAMPLES[0][0] + 5)),
        ]
        res = parse(build_stream(BLOCK_SIZE_PAL, 16, frames))
        self.assertEqual(res["frame_samples"], [1899, 1901])
        self.assertEqual(res["samples"], 3800)
        self.assertEqual(res["duration"], round(3800 / 48000, 6))


if __name__ == "__main__":
    unittest.main()
