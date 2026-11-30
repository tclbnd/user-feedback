import struct
import unittest
import zlib
from pathlib import Path

from sbprokit.sbpro import (
    PREDICTOR_MAX,
    PREDICTOR_MIN,
    SbProError,
    parse,
)

MAGIC = b"SBPRO000"


def build(sample_rate=22050, channels=1, bits=4, packets=(b"")):
    """Assemble a minimal SBPRO000 container from raw packet payloads."""
    out = bytearray(MAGIC)
    out += struct.pack("<HBBI", sample_rate, channels, bits, len(packets))
    for payload in packets:
        out += struct.pack("<I", len(payload))
        out += payload
    return bytes(out)


def reference_decode(channels, bits, packets):
    """Independent, straightforward reimplementation of the FFmpeg spec.

    Kept deliberately separate from the production code so the tests do
    not simply re-assert the implementation against itself.
    """
    states = [[0, 0] for _ in range(channels)]
    phase3 = 0
    out = []
    have_ref = False

    def expand(st, nibble, size):
        sign = nibble & (1 << (size - 1))
        delta = nibble & ((1 << (size - 1)) - 1)
        st[0] += (-1 if sign else 1) * (delta << (7 + st[1]))
        st[0] = max(PREDICTOR_MIN, min(PREDICTOR_MAX, st[0]))
        if delta >= 6 and st[1] < 3:
            st[1] += 1
        elif delta == 0 and st[1] > 0:
            st[1] -= 1
        return st[0]

    for pkt in packets:
        if not pkt:
            continue
        if not have_ref:
            for ch in range(channels):
                ref = 128 * (pkt[ch] - 0x80)
                states[ch][0] = ref
                out.append(ref)
            pkt = pkt[channels:]
            have_ref = True

        codewords = []
        if bits == 4:
            for byte in pkt:
                codewords += [((byte >> 4) & 0x0F, 4), (byte & 0x0F, 4)]
        elif bits == 2:
            for byte in pkt:
                codewords += [
                    (byte & 0x03, 2),
                    ((byte >> 2) & 0x03, 2),
                    ((byte >> 4) & 0x03, 2),
                    ((byte >> 6) & 0x03, 2),
                ]
        else:
            for byte in pkt:
                if phase3 == 0:
                    codewords += [
                        (byte & 0x03, 2),
                        ((byte >> 2) & 0x07, 3),
                        ((byte >> 5) & 0x07, 3),
                    ]
                    phase3 = 1
                else:
                    codewords += [
                        (byte & 0x07, 3),
                        ((byte >> 3) & 0x07, 3),
                        ((byte >> 6) & 0x03, 2),
                    ]
                    phase3 = 0

        for index, (nibble, size) in enumerate(codewords):
            out.append(expand(states[index % channels], nibble, size))
    return out


class TestSbPro(unittest.TestCase):
    # ------------------------------------------------------------------
    # Shipped examples
    # ------------------------------------------------------------------
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.sbpro"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertIn(res["bits"], (2, 3, 4))
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(SbProError):
            parse(b"BADMAGIC" + b"\x00" * 16)

    # ------------------------------------------------------------------
    # 4-bit mono: hand-derived golden vector (first example packet).
    # ------------------------------------------------------------------
    def test_4bit_mono_golden_vector(self):
        payload = bytes([0x80, 0x12, 0x3A, 0x41, 0x9B, 0x20, 0xC3, 0x14])
        res = parse(build(channels=1, bits=4, packets=(payload,)))
        expected = [0, 128, 384, 768, 512, 1024, 1152, 1024]
        self.assertEqual(res["first_samples"], expected)
        # 1 reference + 2 nibbles * 7 compressed bytes.
        self.assertEqual(res["samples"], 15)

    def test_4bit_nibble_order_high_then_low(self):
        # nibble A=1 then B=2, step stays 0; +128 then +256.
        payload = bytes([0x80, 0x12])
        res = parse(build(channels=1, bits=4, packets=(payload,)))
        self.assertEqual(res["first_samples"], [0, 128, 384])

    # ------------------------------------------------------------------
    # 2-bit mono
    # ------------------------------------------------------------------
    def test_2bit_mono_lsb_first_unpack(self):
        # byte 0b11_10_01_00 -> codewords 0,1,2,3 (LSB first).
        payload = bytes([0x80, 0b11100100])
        res = parse(build(channels=1, bits=2, packets=(payload,)))
        # 2-bit codewords: bit1 is sign, bit0 is magnitude (shift 7).
        # 0 -> +0; 1 -> +128; 2 (sign, mag 0) -> -0; 3 -> -128.
        self.assertEqual(res["first_samples"], [0, 0, 128, 128, 0])

    def test_2bit_step_never_moves(self):
        # Magnitude is only ever 0..1 for 2-bit, so step stays at 0 and
        # every sample moves by exactly -128, 0, or +128.
        payload = bytes([0x80]) + bytes([0xFF, 0x00, 0x55, 0xAA])
        res = parse(build(channels=1, bits=2, packets=(payload,)))
        deltas = [b - a for a, b in zip(res["first_samples"], res["first_samples"][1:])]
        self.assertTrue(all(d in (-128, 0, 128) for d in deltas))

    # ------------------------------------------------------------------
    # 2.6-bit (3-bit) mono: the stateful two-phase layout.
    # ------------------------------------------------------------------
    def test_3bit_phase0_layout_2_3_3(self):
        # byte 0xFF, phase-0 layout (2-bit, 3-bit, 3-bit LSB first):
        #   cw3 size2 (sign+mag1) -> -128
        #   cw7 size3 (sign+mag3) -> -384, step 0->1
        #   cw7 size3 at step1    -> -384 - 3*256 = -1152... clamped path
        payload = bytes([0x80, 0xFF])
        res = parse(build(channels=1, bits=3, packets=(payload,)))
        self.assertEqual(res["first_samples"], [0, -128, -512, -896])

    def test_3bit_phase1_layout_3_3_2_across_bytes(self):
        # First byte sets phase3=1; second byte must use 3+3+2 layout.
        payload = bytes([0x80, 0x00, 0x9C])
        res = parse(build(channels=1, bits=3, packets=(payload,)))
        # First byte (phase 0): codewords 0,0,0 -> three unchanged samples.
        # Second byte 0x9C = 10_011_100, phase-1 fields (low3, mid3, high2),
        # step stays 0 throughout (every magnitude is below 6):
        #   low3  = 100 = nib 4: sign=1, mag=0 -> signed zero, predictor 0
        #   mid3  = 011 = nib 3: sign=0, mag=3 -> 0 + 3*128 = 384
        #   high2 = 10  = nib 2: sign=1, mag=0 -> signed zero, stays 384
        self.assertEqual(
            res["first_samples"], [0, 0, 0, 0, 0, 384, 384]
        )

    def test_3bit_rejects_stereo(self):
        with self.assertRaises(SbProError):
            parse(build(channels=2, bits=3, packets=(bytes([0, 0]),)))

    # ------------------------------------------------------------------
    # Stereo: independent per-channel state, no crosstalk.
    # ------------------------------------------------------------------
    def test_stereo_reference_and_interleaving(self):
        payload = bytes([0x88, 0x70])
        res = parse(build(channels=2, bits=2, packets=(payload,)))
        self.assertEqual(res["first_samples"], [1024, -2048])
        self.assertEqual(res["samples"], 1)

    def test_stereo_4bit_channels_are_independent(self):
        # Byte 0x18 -> high nibble 1 (positive, left) and low nibble 8
        # (sign set, magnitude 0, right); repeated twice.
        payload = bytes([0x80, 0x80]) + bytes([0x18, 0x18])
        res = parse(build(channels=2, bits=4, packets=(payload,)))
        pcm = res["first_samples"]
        # L0, R0 references; L: +128 then +128; R: signed zero twice.
        self.assertEqual(pcm, [0, 0, 128, 0, 256, 0])
        self.assertTrue(all(pcm[i] >= 0 for i in range(0, len(pcm), 2)))

    def test_stereo_step_state_does_not_cross_channels(self):
        # 2-bit E4 -> codewords 0,1,2,3 routed L,R,L,R. 2-bit magnitudes
        # are at most 1, so neither channel's step may leave zero.
        payload = bytes([0x80, 0x80, 0xE4])
        res = parse(build(channels=2, bits=2, packets=(payload,)))
        self.assertEqual(res["first_samples"], [0, 0, 0, 128, 0, 0])

    def test_stereo_4bit_step_is_per_channel(self):
        # Left's first nibble 6 raises its own step; right's nibble 0
        # must keep right's step at zero. A shared-state decoder would
        # let right inherit left's step and produce a wrong second sample.
        payload = bytes([0x80, 0x80, 0x60, 0x10])
        res = parse(build(channels=2, bits=4, packets=(payload,)))
        pcm = res["first_samples"]
        # L0=0,R0=0; L1=+768(step->1); R1=0(step stays 0);
        # L2 nibble1 at step1 -> +256; R2 nibble0 -> stays 0.
        self.assertEqual(pcm, [0, 0, 768, 0, 1024, 0])

    # ------------------------------------------------------------------
    # Cross-packet state continuity.
    # ------------------------------------------------------------------
    def test_state_persists_across_packets_4bit(self):
        single = build(channels=1, bits=4, packets=(bytes([0x80, 0x12, 0x34]),))
        split = build(
            channels=1,
            bits=4,
            packets=(bytes([0x80, 0x12]), bytes([0x34])),
        )
        self.assertEqual(parse(split)["crc32"], parse(single)["crc32"])
        self.assertEqual(
            parse(split)["first_samples"], parse(single)["first_samples"]
        )

    def test_second_packet_has_no_reference_sample(self):
        # The second packet's first byte must decode as compressed data,
        # not reset the predictor.
        res = parse(
            build(channels=1, bits=4, packets=(bytes([0x80, 0x10]), bytes([0x10])))
        )
        # ref 0; nibble1 -> +128; nibble0 -> stays; then next packet
        # nibble1 -> +128 again (predictor never re-initialised).
        self.assertEqual(res["first_samples"], [0, 128, 128, 256, 256])

    def test_3bit_phase_persists_across_packets(self):
        single = build(
            channels=1, bits=3, packets=(bytes([0x80, 0x01, 0x02]),)
        )
        split = build(
            channels=1,
            bits=3,
            packets=(bytes([0x80, 0x01]), bytes([0x02])),
        )
        self.assertEqual(parse(split)["crc32"], parse(single)["crc32"])

    def test_empty_packets_are_skipped_without_reset(self):
        with_empty = build(
            channels=1,
            bits=4,
            packets=(bytes([0x80, 0x10]), b"", bytes([0x10])),
        )
        without = build(
            channels=1, bits=4, packets=(bytes([0x80, 0x10]), bytes([0x10]))
        )
        self.assertEqual(
            parse(with_empty)["crc32"], parse(without)["crc32"]
        )

    def test_first_packet_empty_reference_comes_later(self):
        # Leading empty packet must not consume the reference slot.
        res = parse(
            build(channels=1, bits=4, packets=(b"", bytes([0x80, 0x10])))
        )
        self.assertEqual(res["first_samples"], [0, 128, 128])

    # ------------------------------------------------------------------
    # Predictor clamping and step adaptation
    # ------------------------------------------------------------------
    def test_predictor_clamps_to_ffmpeg_limits(self):
        # Repeated +7 codewords at growing steps saturate at +16256.
        payload = bytes([0x80]) + bytes([0x77] * 12)
        res = parse(build(channels=1, bits=4, packets=(payload,)))
        self.assertLessEqual(res["peak"], PREDICTOR_MAX)

        payload_neg = bytes([0x80]) + bytes([0xFF] * 12)
        res_neg = parse(build(channels=1, bits=4, packets=(payload_neg,)))
        self.assertEqual(res_neg["peak"], -PREDICTOR_MIN)

    def test_step_adaptation_up_and_down(self):
        # Byte 0x60 -> nibbles 6 (delta 6, step 0->1) and 0 (step 1->0).
        # Byte 0x00 -> two more zero nibbles keeping the predictor fixed.
        payload = bytes([0x80, 0x60, 0x00])
        res = parse(build(channels=1, bits=4, packets=(payload,)))
        self.assertEqual(
            res["first_samples"], [0, 768, 768, 768, 768]
        )

    # ------------------------------------------------------------------
    # Output contract
    # ------------------------------------------------------------------
    def test_output_contract_fields(self):
        res = parse(
            build(
                sample_rate=8000,
                channels=1,
                bits=4,
                packets=(bytes([0x80, 0x12]),),
            )
        )
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["bits"], 4)
        self.assertEqual(res["sample_rate"], 8000)
        self.assertEqual(res["packets"], 1)
        self.assertEqual(res["samples"], 3)
        self.assertEqual(res["duration"], round(3 / 8000, 6))
        self.assertEqual(res["peak"], 384)
        self.assertEqual(res["first_samples"], [0, 128, 384])
        pcm = struct.pack("<3h", 0, 128, 384)
        self.assertEqual(res["crc32"], "%08x" % (zlib.crc32(pcm) & 0xFFFFFFFF))

    def test_zero_packet_stream(self):
        res = parse(build(channels=1, bits=4, packets=()))
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["duration"], 0.0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["crc32"], "%08x" % (zlib.crc32(b"") & 0xFFFFFFFF))

    def test_stereo_sample_count_is_per_channel(self):
        # 2 references + 4 codewords = 6 interleaved samples -> 3/ch.
        payload = bytes([0x80, 0x80, 0x00])
        res = parse(build(channels=2, bits=2, packets=(payload,)))
        self.assertEqual(res["samples"], 3)

    def test_matches_independent_reference_implementation(self):
        cases = [
            (1, 4, (bytes([0x81, 0x37, 0xF2, 0x6A]),)),
            (1, 2, (bytes([0x7F, 0x4D, 0x91, 0xC3]),)),
            (1, 3, (bytes([0x90, 0x7A, 0x1D, 0xE4]),)),
            (2, 4, (bytes([0x88, 0x70, 0x37, 0xF2]), bytes([0x6A, 0x0C]))),
            (2, 2, (bytes([0x88, 0x70, 0x4D, 0x91]), b"", bytes([0xC3]))),
            (1, 3, (bytes([0x90, 0x7A]), bytes([0x1D, 0xE4, 0x55]))),
        ]
        for channels, bits, packets in cases:
            with self.subTest(channels=channels, bits=bits):
                res = parse(build(channels=channels, bits=bits, packets=packets))
                golden = reference_decode(channels, bits, list(packets))
                self.assertEqual(res["first_samples"], golden[:8])
                self.assertEqual(res["samples"], len(golden) // channels)
                pcm = struct.pack("<%dh" % len(golden), *golden)
                self.assertEqual(
                    res["crc32"], "%08x" % (zlib.crc32(pcm) & 0xFFFFFFFF)
                )

    # ------------------------------------------------------------------
    # Invalid input rejection
    # ------------------------------------------------------------------
    def test_reject_non_bytes_input(self):
        with self.assertRaises(SbProError):
            parse("not bytes")

    def test_reject_truncated_header(self):
        with self.assertRaises(SbProError):
            parse(MAGIC + b"\x00" * 4)

    def test_reject_zero_sample_rate(self):
        with self.assertRaises(SbProError):
            parse(build(sample_rate=0, packets=(bytes([0x80]),)))

    def test_reject_bad_channel_count(self):
        with self.assertRaises(SbProError):
            parse(build(channels=3, packets=(bytes([0, 0, 0]),)))

    def test_reject_bad_bit_width(self):
        with self.assertRaises(SbProError):
            parse(build(bits=5, packets=(bytes([0x80]),)))

    def test_reject_truncated_packet_header(self):
        data = bytearray(build(packets=(bytes([0x80]),)))
        with self.assertRaises(SbProError):
            parse(bytes(data[:-2]))

    def test_reject_truncated_packet_payload(self):
        data = bytearray(build(packets=(bytes([0x80, 0x12]),)))
        with self.assertRaises(SbProError):
            parse(bytes(data[:-1]))

    def test_reject_trailing_bytes(self):
        data = bytearray(build(packets=(bytes([0x80]),)))
        data += b"\x00"
        with self.assertRaises(SbProError):
            parse(bytes(data))

    def test_reject_insufficient_reference_bytes_stereo(self):
        # First non-empty stereo packet must hold two reference bytes.
        with self.assertRaises(SbProError):
            parse(build(channels=2, bits=2, packets=(bytes([0x80]),)))

    def test_bytearray_input_accepted(self):
        data = bytearray(build(packets=(bytes([0x80, 0x10]),)))
        res = parse(data)
        self.assertEqual(res["first_samples"], [0, 128, 128])


if __name__ == "__main__":
    unittest.main()
