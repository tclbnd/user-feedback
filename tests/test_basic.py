import struct
import unittest
import zlib

from wnvkit.wnv import WnvError, decode_frame, parse


def pack(w, h, pkts):
    return (b"WNV1SEQ0" + struct.pack("<HHH", w, h, len(pkts))
            + b"".join(struct.pack("<I", len(p)) + p for p in pkts))


def hdr(quant_nibble):
    # byte 2 high nibble selects the quantisation gear
    return bytes([0, 0, (quant_nibble & 0xF) << 4, 0, 0, 0, 0, 0])


class BasicTests(unittest.TestCase):
    def test_zero_deltas(self):
        # All 0 bits -> VLC symbol 0 (1 bit) for every Y/U/V sample -> all-zero YUV422P
        pkt = bytes([0, 0, 0x50, 0, 0, 0, 0, 0]) + bytes(8)
        out = parse(pack(4, 2, [pkt]))
        self.assertTrue(out["frames"][0]["ok"])
        self.assertEqual(out["frames"][0]["crc32"], "%08x" % zlib.crc32(bytes(16)))

    def test_bad_magic(self):
        with self.assertRaises(WnvError):
            parse(b"NOTWNV1!" + bytes(16))


class LeVlcTests(unittest.TestCase):
    def _encode_vlc(self, sym):
        from wnvkit.wnv import VLC_ENTRIES
        for code, length, s in VLC_ENTRIES:
            if s == sym:
                return code, length
        raise AssertionError(sym)

    def _stream(self, syms, extra=b""):
        bits = []
        for sym in syms:
            code, length = self._encode_vlc(sym)
            for k in range(length):
                bits.append((code >> k) & 1)
        out = bytearray((len(bits) + 7) // 8)
        for idx, bit in enumerate(bits):
            out[idx >> 3] |= bit << (idx & 7)
        return bytes(out) + extra

    def test_positive_delta_is_lsb_first(self):
        # symbol +1 is the LE code 0b001 (3 bits); a big-endian reader
        # would see symbol 0 on the first zero bit and mis-decode it.
        # samples per 4x2 frame: Y0 U Y1 V repeated 4 times = 16 codes
        pkt = hdr(5) + self._stream([1] + [0] * 15)
        yuv = decode_frame(pkt, 4, 2)
        y = yuv[:8]
        # first Y sample: 0 + 1 * step (q5 -> shift 2 -> 4), then the
        # predictor holds so the remaining Y samples stay at 4
        self.assertEqual(y, bytes([4] * 8))

    def test_negative_delta_wraps(self):
        # first Y0: escape magnitude 8 (shift 2 -> 6 raw bits);
        # next code -1 applies to U0: 0 + (-1)*4 wraps to 252.
        bits = []
        code, length = self._encode_vlc(8)
        bits += [(code >> k) & 1 for k in range(length)]
        bits += [(2 >> k) & 1 for k in range(6)]  # raw 2 << 2 = 8
        code, length = self._encode_vlc(-1)
        bits += [(code >> k) & 1 for k in range(length)]
        bits += [0] * 14  # remaining samples: symbol 0 (1 zero bit each)
        body = bytearray((len(bits) + 7) // 8)
        for idx, bit in enumerate(bits):
            body[idx >> 3] |= bit << (idx & 7)
        yuv = decode_frame(hdr(5) + bytes(body), 4, 2)
        y_size = 8
        self.assertEqual(yuv[0], 8)        # escape magnitude
        self.assertEqual(yuv[y_size], 252)  # 0 - 4, unsigned wrap

    def test_escape_magnitude(self):
        # q nibble 5 -> shift 2, escape carries 6 raw bits << 2
        bits = []
        code, length = self._encode_vlc(8)
        bits += [(code >> k) & 1 for k in range(length)]
        bits += [(10 >> k) & 1 for k in range(6)]  # raw 10 -> 40
        bits += [0] * 15
        body = bytearray((len(bits) + 7) // 8)
        for idx, bit in enumerate(bits):
            body[idx >> 3] |= bit << (idx & 7)
        yuv = decode_frame(hdr(5) + bytes(body), 4, 2)
        self.assertEqual(yuv[0], 40)


class QuantTests(unittest.TestCase):
    def test_nibble_six_uses_shift_three(self):
        # q=6 previously clamped the step down to 2; the spec step is 2**3=8
        from wnvkit.wnv import VLC_ENTRIES
        syms = [1] + [0] * 15
        bits = []
        from wnvkit.wnv import VLC_ENTRIES
        for sym in syms:
            for code, length, s in VLC_ENTRIES:
                if s == sym:
                    bits += [(code >> k) & 1 for k in range(length)]
                    break
        body = bytearray((len(bits) + 7) // 8)
        for idx, bit in enumerate(bits):
            body[idx >> 3] |= bit << (idx & 7)
        yuv = decode_frame(hdr(6) + bytes(body), 4, 2)
        self.assertEqual(yuv[0], 8)

    def test_nibble_zero_rejected(self):
        with self.assertRaises(WnvError):
            decode_frame(hdr(0) + bytes(8), 4, 2)


class PredictorTests(unittest.TestCase):
    def _delta_stream(self, symbols_per_sample):
        from wnvkit.wnv import VLC_ENTRIES
        bits = []
        for sym in symbols_per_sample:
            for code, length, s in VLC_ENTRIES:
                if s == sym:
                    bits += [(code >> k) & 1 for k in range(length)]
                    break
            else:
                raise AssertionError(sym)
        body = bytearray((len(bits) + 7) // 8)
        for idx, bit in enumerate(bits):
            body[idx >> 3] |= bit << (idx & 7)
        return bytes(body)

    def test_predictor_carries_across_rows(self):
        # 4x2 frame, 4 luma samples per row: give every sample a +1 delta
        # (q5 -> step 4). With row reset the second row would restart at 0.
        syms = [1] * 16
        yuv = decode_frame(hdr(5) + self._delta_stream(syms), 4, 2)
        y = yuv[:8]
        self.assertEqual(y, bytes(v * 4 for v in range(1, 9)))

    def test_even_odd_luma_share_one_predictor(self):
        # first Y0=+1, next Y1=+1 as well: Y1 must build on Y0's value
        syms = [1, 0, 1, 0] + [0] * 12
        yuv = decode_frame(hdr(5) + self._delta_stream(syms), 4, 2)
        y = yuv[:8]
        self.assertEqual(y[0], 4)
        self.assertEqual(y[1], 8)


class TruncationTests(unittest.TestCase):
    def test_short_header_packet_rejected(self):
        with self.assertRaises(WnvError):
            decode_frame(bytes(7), 4, 2)

    def test_bitstream_overrun_marked_bad_frame(self):
        # header fine but payload too short for the required VLC samples
        pkt = hdr(5) + b"\x00"  # only 8 bits, frame needs many more
        out = parse(pack(4, 2, [pkt]))
        self.assertFalse(out["frames"][0]["ok"])
        self.assertIsNone(out["frames"][0]["crc32"])

    def test_invalid_vlc_marked_bad_frame(self):
        # 0b111111111 (nine ones) matches no code
        pkt = hdr(5) + bytes([0xFF, 0xFF])
        out = parse(pack(2, 1, [pkt]))
        self.assertFalse(out["frames"][0]["ok"])


if __name__ == "__main__":
    unittest.main()
