import pathlib
import struct
import unittest

from psxadpcmkit.psxadpcm import PsxAdpcmError, parse

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


def block(shift=0, filt=0, flag=0, data=b""):
    """Build a 16-byte SPU ADPCM block; `data` is padded with zeroes."""
    hdr = ((filt & 0x0F) << 4) | (shift & 0x0F)
    body = bytes(data) + b"\x00" * (14 - len(data))
    return bytes([hdr, flag]) + body


def const_block(sample, flag=0, blocks=1):
    """`blocks` blocks whose 28 decoded samples all equal `sample`
    (filter 0, shift 12, so each nibble is the sample value)."""
    byte = (sample & 0x0F) * 0x11
    return [block(shift=12, filt=0, flag=flag, data=bytes([byte]) * 14)
            for _ in range(blocks)]


def make_psxa(ch_blocks, sample_rate=22050, interleave=None, reserved=0,
              magic=b"PSXADPCM", trailing=b""):
    """Assemble a PSXADPCM container from per-channel block lists."""
    channels = len(ch_blocks)
    if interleave is None:
        interleave = 0 if channels == 1 else 16
    if channels == 1:
        payload = b"".join(ch_blocks[0])
    else:
        per_chunk = interleave // 16
        n_chunks = max((len(b) + per_chunk - 1) // per_chunk for b in ch_blocks)
        parts = []
        for i in range(n_chunks):
            for blks in ch_blocks:
                chunk = b"".join(blks[i * per_chunk : (i + 1) * per_chunk])
                parts.append(chunk.ljust(interleave, b"\x00"))
        payload = b"".join(parts)
    hdr = struct.pack("<8sIHHII", magic, sample_rate, channels, reserved,
                      interleave, len(payload))
    return hdr + payload + trailing


class PsxAdpcmExampleTests(unittest.TestCase):
    def test_examples_smoke(self):
        r1 = parse((EX / "spu_mono.psxa").read_bytes())
        self.assertEqual(r1["channels"], 1)
        self.assertGreater(r1["samples"], 0)
        self.assertIn("crc32", r1)

        r2 = parse((EX / "spu_stereo.psxa").read_bytes())
        self.assertEqual(r2["channels"], 2)
        self.assertGreater(r2["samples"], 0)
        self.assertIn("crc32", r2)

    def test_mono_example_exact(self):
        r = parse((EX / "spu_mono.psxa").read_bytes())
        self.assertEqual(r["sample_rate"], 22050)
        self.assertEqual(r["interleave"], 0)
        self.assertEqual(r["blocks_per_channel"], 2)
        self.assertEqual(r["samples"], 56)
        self.assertEqual(r["duration"], 0.00254)
        self.assertEqual(r["peak"], 112)
        self.assertEqual(r["first_samples"], [16, 16, 48, 48, 80, 80, -32, -32])
        self.assertEqual(r["crc32"], "4776581b")

    def test_stereo_example_exact(self):
        r = parse((EX / "spu_stereo.psxa").read_bytes())
        self.assertEqual(r["sample_rate"], 44100)
        self.assertEqual(r["interleave"], 32)
        self.assertEqual(r["blocks_per_channel"], 4)
        self.assertEqual(r["samples"], 112)
        self.assertEqual(r["duration"], 0.00254)
        # Hand-computed: ch0 filter1/shift5, ch1 filter2/shift4, interleaved.
        self.assertEqual(r["first_samples"],
                         [-768, 1792, -1104, 4244, -1035, 6426, -586, 7586])
        self.assertEqual(r["crc32"], "4e90cb4c")


class PsxAdpcmBlockDecodeTests(unittest.TestCase):
    def test_nibble_order_low_first(self):
        # 0x12 must decode as low nibble (2) then high nibble (1).
        data = make_psxa([[block(shift=12, filt=0, data=b"\x12")]])
        r = parse(data)
        self.assertEqual(r["first_samples"][:2], [2, 1])

    def test_signed_nibbles(self):
        # 0xf8 decodes low nibble first: 8 -> -8, then f -> -1.
        data = make_psxa([[block(shift=12, filt=0, data=b"\xf8")]])
        r = parse(data)
        self.assertEqual(r["first_samples"][:2], [-8, -1])

    def test_filter1_prediction_with_rounding(self):
        # nibbles 3, 0: s0 = 3; s1 = (3*60 + 32) >> 6 = 3 (rounded, not 2).
        data = make_psxa([[block(shift=12, filt=1, data=b"\x03")]])
        r = parse(data)
        self.assertEqual(r["first_samples"][:2], [3, 3])

    def test_filter2_uses_both_history_samples(self):
        # nibbles 1, 0, 2: s0=1; s1=(1*115+32)>>6=2;
        # s2 = 2 + (2*115 - 1*52 + 32) >> 6 = 2 + 3 = 5.
        data = make_psxa([[block(shift=12, filt=2, data=b"\x01\x02\x00")]])
        r = parse(data)
        self.assertEqual(r["first_samples"][:3], [1, 2, 5])

    def test_all_five_filters_accepted(self):
        for filt in range(5):
            data = make_psxa([[block(shift=12, filt=filt, data=b"\x11" * 14)]])
            self.assertEqual(parse(data)["samples"], 28)

    def test_saturation_clamps_to_int16(self):
        # shift 0, nibble 7 -> delta 28672; filter 1 accumulates the
        # prediction, so the sum must clip at 32767.
        data = make_psxa([[block(shift=0, filt=1, data=b"\x77" * 14)]])
        r = parse(data)
        self.assertEqual(r["first_samples"][:3], [28672, 32767, 32767])
        self.assertEqual(r["peak"], 32767)
        # nibble -8 -> delta -32768; the negative sum clips at -32768.
        data = make_psxa([[block(shift=0, filt=1, data=b"\x88" * 14)]])
        r = parse(data)
        self.assertEqual(r["first_samples"][:3], [-32768, -32768, -32768])

    def test_illegal_shift_falls_back(self):
        # Reserved shift 15 must fall back to 12, not shift the sample away.
        for shift in (13, 14, 15):
            data = make_psxa([[block(shift=shift, filt=0, data=b"\x01")]])
            r = parse(data)
            self.assertEqual(r["first_samples"][0], 1)

    def test_invalid_filter_index_raises(self):
        for filt in (5, 6, 7, 15):
            data = make_psxa([[block(shift=0, filt=filt)]])
            with self.assertRaises(PsxAdpcmError):
                parse(data)


class PsxAdpcmFlagTests(unittest.TestCase):
    def test_end_flag_stops_decoding(self):
        # Third block even carries an invalid filter: it must be ignored.
        blocks = const_block(1, flag=0x00) + const_block(2, flag=0x01) \
            + [block(shift=0, filt=5)]
        r = parse(make_psxa([blocks]))
        self.assertEqual(r["blocks_per_channel"], 2)
        self.assertEqual(r["samples"], 56)
        self.assertEqual(r["first_samples"], [1] * 8)

    def test_loop_start_flag_does_not_stop_decoding(self):
        blocks = const_block(3, flag=0x04) + const_block(4, flag=0x00)
        r = parse(make_psxa([blocks]))
        self.assertEqual(r["blocks_per_channel"], 2)
        self.assertEqual(r["samples"], 56)

    def test_loop_start_and_end_terminates_after_block(self):
        blocks = const_block(5, flag=0x04) + const_block(6, flag=0x05) \
            + const_block(7, flag=0x00)
        r = parse(make_psxa([blocks]))
        self.assertEqual(r["blocks_per_channel"], 2)
        self.assertEqual(r["samples"], 56)

    def test_shorter_channel_zero_padded_with_silence(self):
        # ch0: two blocks, ends via flag; ch1: one block ends, then a garbage
        # block (invalid filter) that must be skipped as silence.
        ch0 = const_block(1, flag=0x00) + const_block(1, flag=0x01)
        ch1 = const_block(2, flag=0x01) + [block(shift=0, filt=5)]
        r = parse(make_psxa([ch0, ch1], interleave=16))
        self.assertEqual(r["blocks_per_channel"], 2)
        self.assertEqual(r["samples"], 56)
        self.assertEqual(r["first_samples"], [1, 2] * 4)
        # After ch1 ends, its frames are zero-padded while ch0 continues:
        # frames 0..27 -> (1, 2); frames 28..55 -> (1, 0).
        expect = []
        for i in range(56):
            expect.append(1)
            expect.append(2 if i < 28 else 0)
        import zlib
        self.assertEqual(r["crc32"],
                         f"{zlib.crc32(struct.pack('<112h', *expect)) & 0xFFFFFFFF:08x}")


class PsxAdpcmMultiChannelTests(unittest.TestCase):
    def test_three_channels_with_interleave_stride(self):
        chans = [const_block(i + 1, blocks=2) for i in range(3)]
        r = parse(make_psxa(chans, interleave=32))
        self.assertEqual(r["channels"], 3)
        self.assertEqual(r["interleave"], 32)
        self.assertEqual(r["samples"], 56)
        self.assertEqual(r["first_samples"], [1, 2, 3, 1, 2, 3, 1, 2])

    def test_eight_channels(self):
        # Signed 4-bit nibbles range -8..7, so use -1 for the 8th channel.
        chans = [const_block(v) for v in (1, 2, 3, 4, 5, 6, 7, -1)]
        r = parse(make_psxa(chans, interleave=16))
        self.assertEqual(r["channels"], 8)
        self.assertEqual(r["samples"], 28)
        self.assertEqual(r["first_samples"], [1, 2, 3, 4, 5, 6, 7, -1])

    def test_interleave_larger_than_block(self):
        # interleave 48 = 3 blocks per chunk per channel.
        chans = [const_block(1, blocks=3), const_block(2, blocks=3)]
        r = parse(make_psxa(chans, interleave=48))
        self.assertEqual(r["samples"], 84)
        self.assertEqual(r["first_samples"], [1, 2] * 4)


class PsxAdpcmHeaderTests(unittest.TestCase):
    def test_reject_bad_magic(self):
        with self.assertRaises(PsxAdpcmError):
            parse(b"NOPE0000" + b"\x00" * 20)

    def test_reject_short_header(self):
        with self.assertRaises(PsxAdpcmError):
            parse(b"PSXADPCM" + b"\x00" * 10)

    def test_reject_non_bytes(self):
        with self.assertRaises(PsxAdpcmError):
            parse("PSXADPCM")

    def test_reject_zero_sample_rate(self):
        data = make_psxa([const_block(1)], sample_rate=0)
        with self.assertRaises(PsxAdpcmError):
            parse(data)

    def test_reject_bad_channel_count(self):
        for channels in (0, 9):
            data = struct.pack("<8sIHHII", b"PSXADPCM", 22050, channels, 0, 0, 0)
            with self.assertRaises(PsxAdpcmError):
                parse(data)

    def test_reject_nonzero_reserved(self):
        data = make_psxa([const_block(1)], reserved=1)
        with self.assertRaises(PsxAdpcmError):
            parse(data)

    def test_reject_misaligned_interleave(self):
        data = make_psxa([const_block(1)], interleave=8)
        with self.assertRaises(PsxAdpcmError):
            parse(data)

    def test_reject_zero_interleave_multichannel(self):
        data = struct.pack("<8sIHHII", b"PSXADPCM", 22050, 2, 0, 0, 32)
        data += b"\x00" * 32
        with self.assertRaises(PsxAdpcmError):
            parse(data)

    def test_reject_misaligned_data_size(self):
        # Mono payload not a multiple of 16.
        data = struct.pack("<8sIHHII", b"PSXADPCM", 22050, 1, 0, 0, 8)
        with self.assertRaises(PsxAdpcmError):
            parse(data + b"\x00" * 8)
        # Stereo payload not a multiple of channels * interleave.
        data = struct.pack("<8sIHHII", b"PSXADPCM", 22050, 2, 0, 16, 48)
        with self.assertRaises(PsxAdpcmError):
            parse(data + b"\x00" * 48)

    def test_reject_truncated_payload(self):
        data = struct.pack("<8sIHHII", b"PSXADPCM", 22050, 1, 0, 0, 32)
        with self.assertRaises(PsxAdpcmError):
            parse(data + b"\x00" * 16)

    def test_trailing_bytes_ignored(self):
        base = make_psxa([const_block(1)])
        extended = base + b"\xde\xad\xbe\xef"
        self.assertEqual(parse(base), parse(extended))

    def test_empty_payload_allowed(self):
        r = parse(make_psxa([[]]))
        self.assertEqual(r["samples"], 0)
        self.assertEqual(r["blocks_per_channel"], 0)
        self.assertEqual(r["peak"], 0)
        self.assertEqual(r["first_samples"], [])
        self.assertEqual(r["duration"], 0.0)
        self.assertEqual(r["crc32"], "00000000")

    def test_bytearray_input_accepted(self):
        data = make_psxa([const_block(1)])
        self.assertEqual(parse(bytearray(data)), parse(data))


if __name__ == "__main__":
    unittest.main()

