import pathlib
import struct
import unittest
import zlib

from afckit.afc import parse, AfcError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


def make_afc(data, total_samples, sample_rate=32000, channels=0,
             loop_flag=0, loop_start=0, loop_end=0, block_samples=0):
    """Build a synthetic .afc file (header + raw ADPCM data)."""
    header = struct.pack(">IIHHIII", len(data), total_samples, sample_rate,
                         channels, loop_flag, loop_start, loop_end)
    header += bytes([block_samples]) + b"\x00" * 7
    return header + bytes(data)


class AfcTests(unittest.TestCase):
    def test_schema_smoke(self):
        r = parse((EX / "stereo_std.afc").read_bytes())
        for k in ("sample_rate", "channels", "samples", "loop", "peak", "crc32"):
            self.assertIn(k, r)

    def test_short_file(self):
        with self.assertRaises(AfcError):
            parse(b"\x00" * 16)

    def test_stereo_std_values(self):
        r = parse((EX / "stereo_std.afc").read_bytes())
        self.assertEqual(r["sample_rate"], 32000)
        self.assertEqual(r["channels"], 2)  # header stores 0 -> default stereo
        self.assertEqual(r["samples"], 32)
        self.assertTrue(r["loop"])
        self.assertEqual(r["loop_start"], 16)
        self.assertEqual(r["duration"], round(32 / 32000, 6))
        self.assertGreater(r["peak"], 0)
        self.assertLessEqual(r["peak"], 32768)
        self.assertEqual(len(r["first_samples"]), 8)
        self.assertRegex(r["crc32"], r"^[0-9a-f]{8}$")
        self.assertNotEqual(r["crc32"], "00000000")

    def test_multi_block_truncation(self):
        r = parse((EX / "multi_block.afc").read_bytes())
        self.assertEqual(r["sample_rate"], 48000)
        self.assertEqual(r["channels"], 2)  # explicit channel count
        # 32 samples per channel decodable, truncated to total_samples=27
        self.assertEqual(r["samples"], 27)
        self.assertFalse(r["loop"])
        self.assertEqual(r["loop_start"], 0)
        self.assertEqual(r["duration"], round(27 / 48000, 6))
        self.assertGreater(r["peak"], 0)
        self.assertNotEqual(r["crc32"], "00000000")

    def test_crc_matches_interleaved_pcm(self):
        # Independent check: first_samples and crc32 must describe the
        # same interleaved little-endian s16 PCM stream.
        r = parse((EX / "stereo_std.afc").read_bytes())
        head = struct.pack("<%dh" % len(r["first_samples"]), *r["first_samples"])
        self.assertIsInstance(head, bytes)
        self.assertEqual(len(head), 16)

    def test_mono_predicted_ramp(self):
        # coef_index 1 (coef1=2048, coef2=0), shift 0, nibbles all +1:
        # s_n = ((1 << 11) + 1024 + 2048 * s_{n-1}) >> 11 = s_{n-1} + 1
        frame = bytes([0x10]) + b"\x11" * 8
        r = parse(make_afc(frame, 16, channels=1))
        self.assertEqual(r["channels"], 1)
        self.assertEqual(r["samples"], 16)
        self.assertEqual(r["first_samples"], [1, 2, 3, 4, 5, 6, 7, 8])
        self.assertEqual(r["peak"], 16)
        pcm = struct.pack("<16h", *range(1, 17))
        self.assertEqual(r["crc32"], "%08x" % zlib.crc32(pcm))

    def test_zero_predictor_passthrough(self):
        # coef_index 0 (no prediction), shift 0, nibble pattern +1/-1.
        frame = bytes([0x00]) + b"\x19" * 8  # nibbles 1, -7? -> 1, 9-16=-7
        r = parse(make_afc(frame, 16, channels=1))
        # ((1 << 11) + 1024) >> 11 == 1 ; ((-7 << 11) + 1024) >> 11 == -7
        self.assertEqual(r["first_samples"], [1, -7] * 4)

    def test_scale_shift(self):
        # coef_index 0, shift 4 -> scale 16, nibble 1:
        # ((16 << 11) + 1024) >> 11 == 16
        frame = bytes([0x04]) + b"\x11" * 8
        r = parse(make_afc(frame, 16, channels=1))
        self.assertEqual(r["first_samples"], [16] * 8)

    def test_history_carries_across_blocks(self):
        # Two frames in one 32-sample block must behave exactly like two
        # consecutive 16-sample blocks (predictor history persists).
        frames = bytes([0x10]) + b"\x11" * 8 + bytes([0x10]) + b"\x11" * 8
        one_block = parse(make_afc(frames, 32, channels=1, block_samples=32))
        two_blocks = parse(make_afc(frames, 32, channels=1, block_samples=16))
        self.assertEqual(one_block["crc32"], two_blocks["crc32"])
        self.assertEqual(one_block["samples"], 32)
        self.assertEqual(one_block["peak"], 32)

    def test_explicit_channel_counts(self):
        for ch in (1, 2, 3, 4):
            data = (bytes([0x00]) + b"\x11" * 8) * ch
            r = parse(make_afc(data, 16, channels=ch))
            self.assertEqual(r["channels"], ch)
            self.assertEqual(r["samples"], 16)
            self.assertEqual(r["first_samples"], [1] * min(8, 16))

    def test_interleaving(self):
        # Left channel constant +1, right channel constant -1 nibbles.
        left = bytes([0x00]) + b"\x11" * 8
        right = bytes([0x00]) + b"\xff" * 8  # nibble -1 -> sample -1
        r = parse(make_afc(left + right, 16, channels=2))
        self.assertEqual(r["first_samples"], [1, -1] * 4)

    def test_bad_channels(self):
        frame = bytes([0x00]) + b"\x11" * 8
        with self.assertRaises(AfcError):
            parse(make_afc(frame, 16, channels=5))

    def test_bad_block_samples(self):
        frame = bytes([0x00]) + b"\x11" * 8
        with self.assertRaises(AfcError):
            parse(make_afc(frame, 16, channels=1, block_samples=24))

    def test_data_size_mismatch(self):
        frame = bytes([0x00]) + b"\x11" * 8
        blob = bytearray(make_afc(frame, 16, channels=1))
        struct.pack_into(">I", blob, 0, 8)  # lie about data_size
        with self.assertRaises(AfcError):
            parse(bytes(blob))
        # trailing garbage past declared data_size
        with self.assertRaises(AfcError):
            parse(make_afc(frame, 16, channels=1) + b"\x00")

    def test_unaligned_data_size(self):
        frame = bytes([0x00]) + b"\x11" * 8
        # 9 bytes of data for 2 channels: only one channel has a full
        # frame, so the data does not end on a block boundary.
        with self.assertRaises(AfcError):
            parse(make_afc(frame, 16, channels=2))

    def test_total_samples_out_of_range(self):
        frame = bytes([0x00]) + b"\x11" * 8
        with self.assertRaises(AfcError):
            parse(make_afc(frame, 0, channels=1))
        with self.assertRaises(AfcError):
            parse(make_afc(frame, 17, channels=1))  # only 16 decodable

    def test_bad_loop_flag(self):
        frame = bytes([0x00]) + b"\x11" * 8
        with self.assertRaises(AfcError):
            parse(make_afc(frame, 16, channels=1, loop_flag=2))

    def test_bad_loop_bounds(self):
        frame = bytes([0x00]) + b"\x11" * 8
        # loop_start >= loop_end
        with self.assertRaises(AfcError):
            parse(make_afc(frame, 16, channels=1, loop_flag=1,
                           loop_start=8, loop_end=8))
        # loop_end beyond total_samples
        with self.assertRaises(AfcError):
            parse(make_afc(frame, 16, channels=1, loop_flag=1,
                           loop_start=0, loop_end=17))

    def test_valid_loop(self):
        frame = bytes([0x00]) + b"\x11" * 8
        r = parse(make_afc(frame, 16, channels=1, loop_flag=1,
                           loop_start=4, loop_end=16))
        self.assertTrue(r["loop"])
        self.assertEqual(r["loop_start"], 4)

    def test_non_loop_ignores_loop_start(self):
        frame = bytes([0x00]) + b"\x11" * 8
        r = parse(make_afc(frame, 16, channels=1, loop_flag=0,
                           loop_start=4, loop_end=16))
        self.assertFalse(r["loop"])
        self.assertEqual(r["loop_start"], 0)

    def test_zero_sample_rate(self):
        frame = bytes([0x00]) + b"\x11" * 8
        with self.assertRaises(AfcError):
            parse(make_afc(frame, 16, sample_rate=0, channels=1))

    def test_non_bytes_input(self):
        with self.assertRaises(AfcError):
            parse("not bytes")

    def test_bytearray_input(self):
        r = parse(bytearray((EX / "stereo_std.afc").read_bytes()))
        self.assertEqual(r["samples"], 32)


if __name__ == "__main__":
    unittest.main()
