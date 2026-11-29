import pathlib
import struct
import unittest
import zlib

import s302mkit.s302m as s302m
from s302mkit.s302m import S302mError, parse, reverse_bits

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


# --------------------------------------------------------------------------
# Builders: encode PCM frames into the AES3 bit layout used by SMPTE 302M.
# Each subframe is ``bits`` audio bits (LSB first) followed by 4 status bits,
# and the resulting bit stream is packed MSB first into bytes.
# --------------------------------------------------------------------------
def encode_payload(frames, channels, bits, status=0b1010):
    stream = []
    for frame in frames:
        if len(frame) != channels:
            raise ValueError("frame has %d channels, expected %d" % (len(frame), channels))
        for sample in frame:
            word = sample & ((1 << bits) - 1)
            for k in range(bits):
                stream.append((word >> k) & 1)
            for k in range(3, -1, -1):
                stream.append((status >> k) & 1)
    if len(stream) % 8:
        raise ValueError("frame size must be byte aligned")
    out = bytearray()
    for i in range(0, len(stream), 8):
        byte = 0
        for bit in stream[i : i + 8]:
            byte = (byte << 1) | bit
        out.append(byte)
    return bytes(out)


def packet_header(payload_len, channels, bits):
    channel_code = channels // 2 - 1
    depth_code = (bits - 16) // 4
    return bytes([0x00, payload_len, channel_code << 6, depth_code << 4])


def make_packet(frames, channels, bits, status=0b1010):
    payload = encode_payload(frames, channels, bits, status)
    return packet_header(len(payload), channels, bits) + payload


def make_container(packets, non_pcm_mode=0, reserved=0):
    out = bytearray(b"S302")
    out += bytes([non_pcm_mode, reserved])
    out += struct.pack("<H", len(packets))
    for pkt in packets:
        out += struct.pack("<I", len(pkt))
        out += pkt
    return bytes(out)


def make_non_pcm_payload(data_type, data, pc_extra=0, preamble_endian=">", bit_reversed=False):
    header = struct.pack(
        preamble_endian + "HHHH",
        s302m.NON_PCM_PA,
        s302m.NON_PCM_PB,
        (data_type & 0x1F) << 8 | pc_extra,
        len(data),
    )
    payload = header + data
    if bit_reversed:
        payload = bytes(s302m._BIT_REVERSE[b] for b in payload)
    return payload


def read_samples(data):
    """Return the interleaved signed samples of an in-memory ``.s302`` blob."""
    _, _, count = struct.unpack_from("<BBH", data, 4)
    pos = 8
    samples = []
    for _ in range(count):
        length = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        pkt = data[pos : pos + length]
        pos += length
        channels, bits = s302m._parse_packet_header(pkt, 0)
        _, pcm, _ = s302m._decode_payload(pkt[4:], channels, bits)
        code, width = ("h", 2) if bits == 16 else ("i", 4)
        samples.extend(struct.unpack("<%d%s" % (len(pcm) // width, code), pcm))
    return samples


def decode_file(path):
    """Return the interleaved signed samples of a ``.s302`` file."""
    return read_samples(pathlib.Path(path).read_bytes())


class BitHelpersTests(unittest.TestCase):
    def test_reverse_bits_matches_string_reversal(self):
        for width in (16, 20, 24):
            for value in (0, 1, 2, 3, (1 << width) - 1, 0x1234 & ((1 << width) - 1)):
                expected = int(format(value, "0%db" % width)[::-1], 2)
                self.assertEqual(reverse_bits(value, width), expected)

    def test_reverse_bits_zero_width(self):
        self.assertEqual(reverse_bits(0xFFFF, 0), 0)


class ExampleDecodeTests(unittest.TestCase):
    def test_stereo_16b_exact_samples(self):
        # Hand-crafted 16-bit vectors encoded LSB-first in AES3 subframes.
        self.assertEqual(
            decode_file(EX / "stereo_16b.s302"),
            [4660, -32767, 32767, -292, 66, -256, 17767, -12817, 1, -1, 9029, -9030],
        )

    def test_surround_24b_arithmetic_ramp(self):
        self.assertEqual(
            decode_file(EX / "surround_24b.s302"),
            [
                -1073741824, -749233408, -424724992, -100216576, 224291840, 548800256,
                873308672, 1197817088, 1522325504, 1846833920, -2123624960, -1799116544,
            ],
        )

    def test_stereo_metadata(self):
        r = parse((EX / "stereo_16b.s302").read_bytes())
        self.assertEqual(r["sample_rate"], 48000)
        self.assertEqual(r["channels"], 2)
        self.assertEqual(r["layout"], "stereo")
        self.assertEqual(r["bits"], 16)
        self.assertEqual(r["sample_fmt"], "s16le")
        self.assertEqual(r["packets"], 2)
        self.assertEqual(r["samples"], 6)
        self.assertEqual(r["non_pcm_types"], [])
        self.assertEqual(r["peak"], 32767)
        self.assertEqual(r["crc32"], "dd58529e")

    def test_surround_metadata(self):
        r = parse((EX / "surround_24b.s302").read_bytes())
        self.assertEqual(r["channels"], 6)
        self.assertEqual(r["layout"], "5.1")
        self.assertEqual(r["bits"], 24)
        self.assertEqual(r["sample_fmt"], "s32le")
        self.assertEqual(r["packets"], 1)
        self.assertEqual(r["samples"], 2)
        self.assertEqual(r["non_pcm_types"], [])
        self.assertEqual(r["peak"], 2123624960)
        self.assertEqual(r["crc32"], "f7fbc318")

    def test_reencoding_examples_round_trips(self):
        for name, channels, bits in (
            ("stereo_16b.s302", 2, 16),
            ("surround_24b.s302", 6, 24),
        ):
            samples = decode_file(EX / name)
            shift = 0 if bits == 16 else 32 - bits
            frames = [
                [value >> shift for value in samples[i : i + channels]]
                for i in range(0, len(samples), channels)
            ]
            payload = encode_payload(frames, channels, bits)
            decoded = s302m._decode_payload(payload, channels, bits)
            self.assertEqual(
                decoded[1],
                struct.pack("<%d%s" % (len(samples), "h" if bits == 16 else "i"), *samples),
            )


class RoundTripTests(unittest.TestCase):
    def test_all_depths_and_channel_counts(self):
        for channels in (2, 4, 6, 8):
            for bits in (16, 20, 24):
                with self.subTest(channels=channels, bits=bits):
                    limit = (1 << (bits - 1)) - 1
                    frames = []
                    for index in range(3):
                        frames.append(
                            [
                                ((index * channels + c) * 7919) % (2 * limit + 1) - limit
                                for c in range(channels)
                            ]
                        )
                    data = make_container([make_packet(frames, channels, bits)])
                    r = parse(data)
                    self.assertEqual(r["channels"], channels)
                    self.assertEqual(r["layout"], s302m.LAYOUTS[channels])
                    self.assertEqual(r["bits"], bits)
                    self.assertEqual(r["sample_fmt"], s302m.SAMPLE_FMTS[bits])
                    self.assertEqual(r["samples"], 3)
                    self.assertEqual(r["packets"], 1)
                    expected = read_samples(data)
                    if bits == 16:
                        want_bytes = struct.pack("<%dh" % len(expected), *expected)
                    else:
                        want_bytes = struct.pack("<%di" % len(expected), *expected)
                    self.assertEqual(r["peak"], max(abs(v) for v in expected))
                    self.assertEqual(r["crc32"], "%08x" % (zlib.crc32(want_bytes) & 0xFFFFFFFF))

    def test_channel_layout_mapping(self):
        self.assertEqual(s302m.LAYOUTS, {2: "stereo", 4: "quad", 6: "5.1", 8: "5.1+downmix"})

    def test_msb_alignment_20_and_24_bit(self):
        for bits, shift in ((20, 12), (24, 8)):
            with self.subTest(bits=bits):
                frames = [[1, -1]]
                data = make_container([make_packet(frames, 2, bits)])
                r = parse(data)
                # Sample 1 in the fixture is the first channel of the frame.
                samples = read_samples(data)
                self.assertEqual(samples, [1 << shift, -(1 << shift)])
                self.assertEqual(r["peak"], 1 << shift)

    def test_sign_extension_limits(self):
        cases = {
            16: (-32768, 32767),
            20: (-(1 << 19), (1 << 19) - 1),
            24: (-(1 << 23), (1 << 23) - 1),
        }
        for bits, (lo, hi) in cases.items():
            with self.subTest(bits=bits):
                data = make_container([make_packet([[lo, hi]], 2, bits)])
                shift = 0 if bits == 16 else 32 - bits
                samples = read_samples(data)
                self.assertEqual(samples, [lo << shift, hi << shift])

    def test_status_bits_are_ignored(self):
        frames = [[123, -456], [7, 8]]
        outputs = set()
        for status in (0b0000, 0b1111, 0b0101, 0b1010):
            data = make_container([make_packet(frames, 2, 16, status=status)])
            outputs.add(parse(data)["crc32"])
        self.assertEqual(len(outputs), 1)


class NonPcmTests(unittest.TestCase):
    def setUp(self):
        self.burst = bytes(range(1, 17))

    def _payload(self, **kwargs):
        return make_non_pcm_payload(0x01, self.burst, **kwargs)

    def _container(self, mode, **kwargs):
        payload = self._payload(**kwargs)
        return make_container([packet_header(len(payload), 2, 16) + payload], non_pcm_mode=mode)

    def test_copy_mode_keeps_raw_payload(self):
        r = parse(self._container(s302m.NON_PCM_COPY))
        self.assertEqual(r["non_pcm_types"], [0x01])
        self.assertEqual(r["packets"], 1)
        self.assertEqual(r["samples"], 0)
        self.assertEqual(r["crc32"], "%08x" % (zlib.crc32(self._payload()) & 0xFFFFFFFF))

    def test_drop_mode_emits_nothing(self):
        r = parse(self._container(s302m.NON_PCM_DROP))
        self.assertEqual(r["non_pcm_types"], [0x01])
        self.assertEqual(r["packets"], 0)
        self.assertEqual(r["samples"], 0)
        self.assertEqual(r["crc32"], "%08x" % (zlib.crc32(b"") & 0xFFFFFFFF))

    def test_decode_copy_mode_keeps_burst_only(self):
        r = parse(self._container(s302m.NON_PCM_DECODE_COPY))
        self.assertEqual(r["non_pcm_types"], [0x01])
        self.assertEqual(r["packets"], 1)
        self.assertEqual(r["crc32"], "%08x" % (zlib.crc32(self.burst) & 0xFFFFFFFF))

    def test_decode_drop_mode_emits_nothing(self):
        r = parse(self._container(s302m.NON_PCM_DECODE_DROP))
        self.assertEqual(r["non_pcm_types"], [0x01])
        self.assertEqual(r["packets"], 0)

    def test_little_endian_preamble(self):
        r = parse(self._container(s302m.NON_PCM_COPY, preamble_endian="<"))
        self.assertEqual(r["non_pcm_types"], [0x01])

    def test_bit_reversed_preamble(self):
        r = parse(self._container(s302m.NON_PCM_DECODE_COPY, bit_reversed=True))
        self.assertEqual(r["non_pcm_types"], [0x01])
        self.assertEqual(r["crc32"], "%08x" % (zlib.crc32(self.burst) & 0xFFFFFFFF))

    def test_data_type_extraction(self):
        payload = make_non_pcm_payload(0x07, self.burst)
        data = make_container(
            [packet_header(len(payload), 2, 16) + payload], non_pcm_mode=s302m.NON_PCM_DROP
        )
        self.assertEqual(parse(data)["non_pcm_types"], [0x07])

    def test_burst_length_overruns_payload(self):
        payload = make_non_pcm_payload(0x01, self.burst)
        tampered = bytearray(payload)
        struct.pack_into(">H", tampered, 6, len(self.burst) + 1)
        data = make_container(
            [packet_header(len(tampered), 2, 16) + bytes(tampered)],
            non_pcm_mode=s302m.NON_PCM_COPY,
        )
        with self.assertRaises(S302mError):
            parse(data)

    def test_truncated_non_pcm_header(self):
        payload = struct.pack(">HH", s302m.NON_PCM_PA, s302m.NON_PCM_PB)
        data = make_container(
            [packet_header(len(payload), 2, 16) + payload],
            non_pcm_mode=s302m.NON_PCM_COPY,
        )
        with self.assertRaises(S302mError):
            parse(data)

    def test_pcm_after_non_pcm_uses_pcm_frame_size(self):
        payload = self._payload()
        pcm = make_packet([[100] * 6], 6, 24)
        data = make_container(
            [packet_header(len(payload), 2, 16) + payload, pcm],
            non_pcm_mode=s302m.NON_PCM_DROP,
        )
        r = parse(data)
        self.assertEqual(r["channels"], 6)
        self.assertEqual(r["bits"], 24)
        self.assertEqual(r["samples"], 1)


class ErrorTests(unittest.TestCase):
    def test_non_bytes_input(self):
        with self.assertRaises(S302mError):
            parse("not bytes")

    def test_short_input(self):
        with self.assertRaises(S302mError):
            parse(b"S302")

    def test_bad_magic(self):
        with self.assertRaises(S302mError):
            parse(b"NOPE" + b"\x00" * 12)

    def test_invalid_non_pcm_mode(self):
        with self.assertRaises(S302mError):
            parse(make_container([], non_pcm_mode=4))

    def test_nonzero_reserved_container_byte(self):
        with self.assertRaises(S302mError):
            parse(make_container([], reserved=1))

    def test_truncated_packet_length(self):
        data = bytearray(make_container([make_packet([[0, 0]], 2, 16)]))
        struct.pack_into("<H", data, 6, 2)  # claim two packets
        with self.assertRaises(S302mError):
            parse(bytes(data))

    def test_packet_shorter_than_header(self):
        bad = make_container([b"\x00\x00"])
        with self.assertRaises(S302mError):
            parse(bad)

    def test_truncated_packet_body(self):
        pkt = make_packet([[0, 0]], 2, 16)
        data = make_container([pkt])
        with self.assertRaises(S302mError):
            parse(data[:-2])

    def test_trailing_bytes(self):
        with self.assertRaises(S302mError):
            parse(make_container([make_packet([[0, 0]], 2, 16)]) + b"\x00")

    def test_reserved_header_byte(self):
        pkt = bytearray(make_packet([[0, 0]], 2, 16))
        pkt[0] = 0x01
        with self.assertRaises(S302mError):
            parse(make_container([bytes(pkt)]))

    def test_payload_length_mismatch(self):
        pkt = bytearray(make_packet([[0, 0]], 2, 16))
        pkt[1] = (pkt[1] + 1) & 0xFF
        with self.assertRaises(S302mError):
            parse(make_container([bytes(pkt)]))

    def test_reserved_header_bits(self):
        pkt = bytearray(make_packet([[0, 0]], 2, 16))
        pkt[2] |= 0x01
        with self.assertRaises(S302mError):
            parse(make_container([bytes(pkt)]))

    def test_unsupported_28_bit_depth(self):
        payload = encode_payload([[0, 0]], 2, 16)
        pkt = bytes([0x00, len(payload), 0x00, 0x30]) + payload
        with self.assertRaises(S302mError):
            parse(make_container([pkt]))

    def test_non_whole_frames(self):
        # 2 channels at 16 bits is a 40-bit frame, so 6 bytes (48 bits) leaves
        # an 8-bit remainder.
        pkt = packet_header(6, 2, 16) + b"\x00" * 6
        with self.assertRaises(S302mError):
            parse(make_container([pkt]))

    def test_mismatched_frame_size_across_packets(self):
        data = make_container([make_packet([[0, 0]], 2, 16), make_packet([[0, 0, 0, 0]], 4, 16)])
        with self.assertRaises(S302mError):
            parse(data)

    def test_mismatched_depth_across_packets(self):
        data = make_container([make_packet([[0, 0]], 2, 16), make_packet([[0, 0]], 2, 24)])
        with self.assertRaises(S302mError):
            parse(data)


if __name__ == "__main__":
    unittest.main()

