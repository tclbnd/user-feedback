import struct
import unittest
from pathlib import Path

from earadpcmkit.earadpcm import EarAdpcmError, parse

TABLE = (0, 240, 460, 392, 0, 0, -208, -220,
         0, 1, 3, 4, 7, 8, 10, 11, 0, -1, -3, -4)


def _sign4(nib):
    nib &= 0xF
    return nib - 16 if nib >= 8 else nib


def _clip16(v):
    return max(-32768, min(32767, v))


def _rng(seed):
    state = [seed]

    def nxt():
        state[0] = (state[0] * 1103515245 + 12345) & 0x7FFFFFFF
        return (state[0] % 60000) - 30000
    return nxt


def _encode_block(targets, cur, prev, swap):
    ctrl = 0x15
    c1, c2, shift = TABLE[1], TABLE[5], 15
    out = bytearray([ctrl])
    nibbles = []
    for target in targets:
        best = None
        for nib in range(16):
            pred = _clip16(
                ((_sign4(nib) << shift) + cur * c1 + prev * c2) >> 8
            )
            err = abs(pred - target)
            if best is None or err < best[0]:
                best = (err, nib, pred)
        _, nib, pred = best
        nibbles.append(nib)
        prev, cur = cur, pred
    for i in range(0, 28, 2):
        out.append((nibbles[i] << 4) | nibbles[i + 1])
    return bytes(out), cur, prev


def _container(variant, channels, rate, packets):
    blob = bytearray(b"EARADPCM")
    blob += struct.pack("<BBHI", variant, channels, rate, len(packets))
    for pkt in packets:
        blob += struct.pack("<I", len(pkt)) + pkt
    return bytes(blob)


def _r2r3_packet(variant, channels, n_blocks, state, rng, escape=False):
    big = variant == 3
    swap = variant == 3
    e32, e16 = (">I", ">h") if big else ("<I", "<h")
    hdr = bytearray(struct.pack(e32, n_blocks * 28))
    hdr += struct.pack(e32, 0)
    if channels == 2:
        hdr += struct.pack(e32, n_blocks * 15)
    body = bytearray()
    raw0 = None
    for bn in range(n_blocks):
        for ch in range(channels):
            cur, prev = state[ch]
            if variant == 3 and escape and bn == 0 and ch == 0:
                raw = [rng() for _ in range(28)]
                body += bytes([0xFE])
                for s in raw:
                    body += struct.pack(e16, s)
                state[ch] = (raw[-1], raw[-2])
                raw0 = raw
                continue
            targets = [rng() for _ in range(28)]
            blk, cur, prev = _encode_block(targets, cur, prev, swap)
            body += blk
            state[ch] = (cur, prev)
    return bytes(hdr) + bytes(body), raw0


def _r1_packet(channels, n_blocks, rng):
    base = (channels + 1) * 4
    hdr = bytearray(struct.pack("<I", n_blocks * 28))
    blobs, offsets, cursor = [], [], 0
    for _ch in range(channels):
        cur, prev = rng(), rng()
        region = bytearray(struct.pack("<hh", cur, prev))
        for _ in range(n_blocks):
            targets = [rng() for _ in range(28)]
            blk, cur, prev = _encode_block(targets, cur, prev, False)
            region += blk
        offsets.append(cursor)
        cursor += len(region)
        blobs.append(bytes(region))
    for off in offsets:
        hdr += struct.pack("<I", off)
    return bytes(hdr) + b"".join(blobs)


class TestEarAdpcm(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.ear"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["variant"], ("r1", "r2", "r3"))
            self.assertIn(res["channels"], (1, 2))
            self.assertGreater(res["sample_rate"], 0)
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_r1_mono_and_stereo(self):
        for channels in (1, 2):
            pkt = _r1_packet(channels, 2, _rng(channels))
            res = parse(_container(1, channels, 22050, [pkt]))
            self.assertEqual(res["variant"], "r1")
            self.assertEqual(res["channels"], channels)
            self.assertEqual(res["samples"], 56)
            self.assertEqual(len(res["first_samples"]), min(8, 56 * channels))

    def test_r2_carries_state_across_packets(self):
        for channels in (1, 2):
            state = [(0, 0) for _ in range(channels)]
            rng = _rng(50 + channels)
            p0, _ = _r2r3_packet(2, channels, 2, state, rng)
            p1, _ = _r2r3_packet(2, channels, 1, state, rng)
            res = parse(_container(2, channels, 44100, [p0, p1]))
            self.assertEqual(res["variant"], "r2")
            self.assertEqual(res["packets"], 2)
            self.assertEqual(res["samples"], 84)
            self.assertEqual(res["duration"], round(84 / 44100, 6))

    def test_r3_big_endian_nibble_swap_and_escape(self):
        for channels in (1, 2):
            state = [(0, 0) for _ in range(channels)]
            rng = _rng(90 + channels)
            p0, raw0 = _r2r3_packet(3, channels, 2, state, rng, escape=True)
            p1, _ = _r2r3_packet(3, channels, 1, state, rng)
            res = parse(_container(3, channels, 48000, [p0, p1]))
            self.assertEqual(res["variant"], "r3")
            self.assertEqual(res["samples"], 84)
            if channels == 1:
                # the R3 escape block emits raw big-endian samples verbatim
                self.assertEqual(res["first_samples"], raw0[:8])

    def test_r3_escape_is_big_endian_pcm(self):
        raw = [1000 + i for i in range(28)]
        pkt = struct.pack(">II", 28, 0) + bytes([0xFE])
        pkt += b"".join(struct.pack(">h", s) for s in raw)
        res = parse(_container(3, 1, 22050, [pkt]))
        self.assertEqual(res["first_samples"], raw[:8])
        self.assertEqual(res["peak"], max(abs(s) for s in raw))

    def test_endianness_is_variant_specific(self):
        # an R3 (big-endian) packet mislabeled as R2 must be rejected
        pkt = struct.pack(">II", 28, 0) + bytes([0x15]) + bytes(14)
        with self.assertRaises(EarAdpcmError):
            parse(_container(2, 1, 22050, [pkt]))
        # and vice-versa
        pkt = struct.pack("<II", 28, 0) + bytes([0x15]) + bytes(14)
        with self.assertRaises(EarAdpcmError):
            parse(_container(3, 1, 22050, [pkt]))

    def test_nibble_order_differs_between_r2_and_r3(self):
        ctrl = 0x04  # zero predictors; output is purely nibble-driven
        payload = bytes([ctrl]) + bytes([0x12]) + bytes(13)
        r2 = parse(_container(2, 1, 22050,
                              [struct.pack("<II", 28, 0) + payload]))
        r3 = parse(_container(3, 1, 22050,
                              [struct.pack(">II", 28, 0) + payload]))
        self.assertEqual(r2["first_samples"][0], 256)      # high nibble 1
        self.assertEqual(r3["first_samples"][0], 512)      # low nibble 2

    def test_escape_block_rejected_for_r1_r2(self):
        pkt = struct.pack("<II", 28, 0) + bytes([0xFE]) + bytes(56)
        with self.assertRaises(EarAdpcmError):
            parse(_container(2, 1, 22050, [pkt]))

    def test_strict_validation(self):
        hdr = lambda v, c, r, n: b"EARADPCM" + struct.pack("<BBHI", v, c, r, n)
        cases = [
            b"NOT_EAR!" + b"\x00" * 16,                  # bad magic
            hdr(9, 1, 22050, 0),                          # bad variant
            hdr(1, 3, 22050, 0),                          # bad channels
            hdr(1, 1, 0, 0),                              # zero rate
            hdr(2, 1, 22050, 1) + b"\x00\x00",            # truncated length
            hdr(1, 1, 22050, 1)
            + struct.pack("<I", 4) + b"\x00" * 4,         # short packet
        ]
        for blob in cases:
            with self.assertRaises(EarAdpcmError):
                parse(blob)

        # invalid sample count (not a multiple of 28)
        bad = hdr(2, 1, 22050, 1) + struct.pack("<I", 23)
        bad += struct.pack("<II", 29, 0) + bytes([0x15]) + bytes(14)
        with self.assertRaises(EarAdpcmError):
            parse(bad)

        # bad coefficient index
        bad = hdr(2, 1, 22050, 1) + struct.pack("<I", 23)
        bad += struct.pack("<II", 28, 0) + bytes([0x55]) + bytes(14)
        with self.assertRaises(EarAdpcmError):
            parse(bad)

        # truncated subframe
        bad = hdr(2, 1, 22050, 1) + struct.pack("<I", 18)
        bad += struct.pack("<II", 28, 0) + bytes([0x15]) + bytes(9)
        with self.assertRaises(EarAdpcmError):
            parse(bad)

        # trailing bytes after final packet
        good = hdr(2, 1, 22050, 1) + struct.pack("<I", 23)
        good += struct.pack("<II", 28, 0) + bytes([0x15]) + bytes(14)
        with self.assertRaises(EarAdpcmError):
            parse(good + b"\x00")

    def test_r1_bad_channel_offset_and_packet_tail(self):
        hdr = b"EARADPCM" + struct.pack("<BBHI", 1, 1, 22050, 1)
        pkt = struct.pack("<II", 28, 999) + bytes(30)
        with self.assertRaises(EarAdpcmError):
            parse(hdr + struct.pack("<I", len(pkt)) + pkt)

        pkt = struct.pack("<II", 28, 0) + struct.pack("<hh", 1, 2)
        pkt += bytes([0x15]) + bytes(14) + b"X"
        with self.assertRaises(EarAdpcmError):
            parse(hdr + struct.pack("<I", len(pkt)) + pkt)

    def test_empty_stream(self):
        res = parse(b"EARADPCM" + struct.pack("<BBHI", 1, 1, 22050, 0))
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["crc32"], "00000000")
        self.assertEqual(res["duration"], 0.0)


if __name__ == "__main__":
    unittest.main()

