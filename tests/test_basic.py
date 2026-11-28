import unittest

from dk3kit.dk3 import Dk3Error, STEP, block, parse


def stream(blocks, align):
    return b"DK3SOUND" + (22050).to_bytes(4, "little") + (2).to_bytes(2, "little") + align.to_bytes(2, "little") + b"".join(blocks)


def header(idx_s=0, idx_d=0):
    # The only codec state in a block header is the two step indices.
    h = bytearray(16)
    h[14], h[15] = idx_s, idx_d
    return bytes(h)


class BasicTests(unittest.TestCase):
    def test_silent_block(self):
        out = parse(stream([bytes(16) + bytes(12)], 28))
        self.assertEqual(out["blocks"], 1)
        self.assertEqual(out["left"]["peak"], out["right"]["peak"])

    def test_bad_magic(self):
        with self.assertRaises(Dk3Error):
            parse(b"WAVEFORM" + bytes(40))

    def test_full_group_is_sixteen_frames(self):
        # One 12-byte payload group codes 16 stereo frames (8 S+D, 8 S-only).
        left, right = block(header() + bytes(12))
        self.assertEqual(len(left), 16)
        self.assertEqual(len(right), 16)
        self.assertEqual(len(block(header() + bytes(24))[0]), 32)

    def test_payload_uses_every_nibble(self):
        # The old decoder consumed only half the nibbles and produced half
        # the duration; a full block must decode all its payload.
        payload = bytes(12 * 5)
        self.assertEqual(len(block(header() + payload)[0]), 16 * 5)

    def test_truncated_final_group_is_skipped(self):
        # A block shorter than one full 12-byte group yields no samples.
        self.assertEqual(block(header() + bytes(4)), ([], []))

    def test_predictor_restarts_at_zero_each_block(self):
        # The container parameters in header bytes 0..9 must not be treated
        # as predictor values. With a zero payload the output stays silent.
        h = bytearray(16)
        h[0:10] = bytes([1, 2, 3, 4, 5, 6, 7, 8, 9, 10])
        left, right = block(bytes(h) + bytes(12))
        self.assertEqual(max(map(abs, left)), 0)
        self.assertEqual(max(map(abs, right)), 0)

    def test_step_indices_come_from_header_end(self):
        # idx 4 -> step 11. First frame: S nibble 1 adds (3*11)>>3 = 4,
        # D nibble 0 adds (1*11)>>3 = 1, so L = 4-1 = 3 and R = 4+1 = 5.
        h = bytearray(header(4, 4))
        payload = bytearray(12)
        payload[0] = 0x10  # high S nibble = 1, low D nibble = 0
        left, right = block(bytes(h) + bytes(payload))
        self.assertEqual(STEP[4], 11)
        self.assertEqual(left[0], 3)
        self.assertEqual(right[0], 5)

    def test_channel_mapping_is_s_minus_and_plus_d(self):
        # First frame: S nibble 1 (+4), D nibble 2 ((5*11)>>3 = 6).
        # Left = S-D = -2, right = S+D = 10.
        h = bytearray(header(4, 4))
        payload = bytearray(12)
        payload[0] = 0x12
        left, right = block(bytes(h) + bytes(payload))
        self.assertEqual(left[0], 4 - 6)
        self.assertEqual(right[0], 4 + 6)

    def test_difference_held_in_sum_only_region(self):
        # After the first 8 S+D frames, D is frozen while S keeps coding.
        h = bytearray(header(4, 4))
        payload = bytearray(12)
        payload[8] = 0x10  # first nibble of the S-only region
        left, right = block(bytes(h) + bytes(payload))
        self.assertEqual(left[8] - left[7], right[8] - right[7])

    def test_index_clamped(self):
        # An out-of-range step index must be clamped, not crash the table.
        h = bytearray(16)
        h[14] = h[15] = 200
        self.assertEqual(len(block(bytes(h) + bytes(12))[0]), 16)


if __name__ == "__main__":
    unittest.main()
