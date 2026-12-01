import struct
import unittest
import zlib
from pathlib import Path

from eacskit.eacs import EacsError, parse

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def container(rate, channels, packets, reserved=0):
    head = b"EACSADPC" + struct.pack("<HBBI", rate, channels, reserved, len(packets))
    body = b"".join(struct.pack("<I", len(p)) + p for p in packets)
    return head + body


def mono_packet(coded, step, predictor, body):
    return struct.pack("<iii", coded, step, predictor) + bytes(body)


def stereo_packet(coded, step_l, step_r, pred_l, pred_r, body):
    return struct.pack("<5i", coded, step_l, step_r, pred_l, pred_r) + bytes(body)


def mono_body(n):
    # 2 nibbles per byte; keep nibbles small so predictors stay in range.
    return bytes(((i & 7) << 4) | ((i * 3) & 7) for i in range((n + 1) // 2))


def stereo_body(n):
    return bytes(((i * 5) & 7) | (((i * 7) & 7) << 4) for i in range(n))


class TestEacsExamples(unittest.TestCase):
    def test_mono_example(self):
        res = parse((EXAMPLES / "eacs_mono.eacs").read_bytes())
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["sample_rate"], 22050)
        self.assertEqual(res["packets"], 1)
        self.assertEqual(res["samples"], 64)
        self.assertEqual(res["duration"], round(64 / 22050, 6))
        self.assertEqual(res["peak"], 32768)
        self.assertEqual(res["first_samples"],
                         [531, 521, 549, 552, 590, 666, 809, 554])
        self.assertEqual(res["crc32"], "ae5e5fe7")
        self.assertEqual(len(res["crc32"]), 8)

    def test_stereo_example(self):
        res = parse((EXAMPLES / "eacs_stereo.eacs").read_bytes())
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["sample_rate"], 44100)
        self.assertEqual(res["packets"], 1)
        self.assertEqual(res["samples"], 48)
        self.assertEqual(res["duration"], round(48 / 44100, 6))
        self.assertEqual(res["peak"], 32768)
        self.assertEqual(res["first_samples"],
                         [635, -1493, 620, -1433, 597, -1466, 559, -1456])
        self.assertEqual(res["crc32"], "35b62551")
        self.assertLess(len(res["first_samples"]), 9)

    def test_crc_matches_interleaved_pcm(self):
        # Independently decode the full streams and confirm the reported CRC is
        # the CRC-32 of interleaved little-endian int16 PCM.
        from eacskit.eacs import _expand
        for name, ch, coded in (("eacs_mono.eacs", 1, 64),
                                ("eacs_stereo.eacs", 2, 48)):
            buf = (EXAMPLES / name).read_bytes()
            pos = 16
            pkt_len = struct.unpack_from("<I", buf, pos)[0]
            pkt = buf[pos + 4:pos + 4 + pkt_len]
            if ch == 1:
                _, step, pred = struct.unpack_from("<iii", pkt, 0)
                state = [pred, step]
                samples = []
                for byte in pkt[12:]:
                    samples.append(_expand(state, byte >> 4))
                    samples.append(_expand(state, byte & 0x0F))
                samples = samples[:coded]
            else:
                _, sl, sr, pl, pr = struct.unpack_from("<5i", pkt, 0)
                state_l = [pl, sl]
                state_r = [pr, sr]
                samples = []
                for frame, byte in enumerate(pkt[20:]):
                    if frame == coded:
                        break
                    samples.append(_expand(state_l, byte >> 4))
                    samples.append(_expand(state_r, byte & 0x0F))
            pcm = struct.pack("<%dh" % len(samples), *samples)
            res = parse(buf)
            self.assertEqual("%08x" % (zlib.crc32(pcm) & 0xFFFFFFFF),
                             res["crc32"])

    def test_crc_of_synthetic_stream(self):
        packets = [
            mono_packet(6, 2, 10, mono_body(6)),
            mono_packet(4, 4, -20, mono_body(4)),
        ]
        data = container(8000, 1, packets)
        res = parse(data)
        from eacskit.eacs import _expand
        all_samples = []
        for pkt in packets:
            coded, step, pred = struct.unpack_from("<iii", pkt, 0)
            state = [pred, step]
            decoded = []
            for byte in pkt[12:]:
                decoded.append(_expand(state, byte >> 4))
                if len(decoded) == coded:
                    break
                decoded.append(_expand(state, byte & 0x0F))
                if len(decoded) == coded:
                    break
            all_samples.extend(decoded)
        pcm = struct.pack("<%dh" % len(all_samples), *all_samples)
        self.assertEqual(res["crc32"],
                         "%08x" % (zlib.crc32(pcm) & 0xFFFFFFFF))
        self.assertEqual(res["samples"], 10)


class TestHeaderValidation(unittest.TestCase):
    def test_reject_bad_magic(self):
        with self.assertRaises(EacsError):
            parse(b"BADEACS!" + b"\x00" * 16)

    def test_reject_short_header(self):
        with self.assertRaises(EacsError):
            parse(b"EACSADPC" + b"\x00" * 7)

    def test_reject_non_bytes(self):
        with self.assertRaises(EacsError):
            parse("EACSADPC" + "\x00" * 8)

    def test_reject_zero_sample_rate(self):
        data = container(0, 1, [mono_packet(2, 0, 0, mono_body(2))])
        with self.assertRaises(EacsError):
            parse(data)

    def test_reject_unsupported_channels(self):
        for ch in (0, 3, 255):
            head = b"EACSADPC" + struct.pack("<HBBI", 22050, ch, 0, 0)
            with self.assertRaises(EacsError):
                parse(head)

    def test_reject_nonzero_reserved(self):
        data = container(22050, 1, [mono_packet(2, 0, 0, mono_body(2))],
                         reserved=1)
        with self.assertRaises(EacsError):
            parse(data)

    def test_empty_stream_is_valid(self):
        res = parse(container(22050, 1, []))
        self.assertEqual(res["packets"], 0)
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["duration"], 0.0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["crc32"], f"{zlib.crc32(b'') & 0xFFFFFFFF:08x}")

    def test_accepts_bytearray(self):
        data = bytearray(container(22050, 1, [mono_packet(2, 0, 0, mono_body(2))]))
        res = parse(data)
        self.assertEqual(res["samples"], 2)


class TestPacketFraming(unittest.TestCase):
    def test_reject_truncated_length_prefix(self):
        good = container(22050, 1, [mono_packet(2, 0, 0, mono_body(2))])
        with self.assertRaises(EacsError):
            parse(good[:-1])

    def test_reject_truncated_packet_body(self):
        pkt = mono_packet(2, 0, 0, mono_body(2))
        data = b"EACSADPC" + struct.pack("<HBBI", 22050, 1, 0, 1)
        data += struct.pack("<I", len(pkt)) + pkt[:-1]
        with self.assertRaises(EacsError):
            parse(data)

    def test_reject_undersized_packet(self):
        # Declared length smaller than the packet header.
        data = b"EACSADPC" + struct.pack("<HBBI", 22050, 1, 0, 1)
        data += struct.pack("<I", 8) + b"\x00" * 8
        with self.assertRaises(EacsError):
            parse(data)

    def test_reject_trailing_bytes(self):
        good = container(22050, 1, [mono_packet(2, 0, 0, mono_body(2))])
        with self.assertRaises(EacsError):
            parse(good + b"\x00")

    def test_reject_missing_declared_packet(self):
        data = b"EACSADPC" + struct.pack("<HBBI", 22050, 1, 0, 2)
        data += struct.pack("<I", 13) + mono_packet(2, 0, 0, mono_body(2))
        with self.assertRaises(EacsError):
            parse(data)


class TestInitialStateAndSampleCount(unittest.TestCase):
    def test_reject_mono_step_index_out_of_range(self):
        for step in (-1, 89):
            data = container(22050, 1, [mono_packet(2, step, 0, mono_body(2))])
            with self.assertRaises(EacsError):
                parse(data)

    def test_reject_mono_predictor_out_of_range(self):
        for pred in (-32769, 32768):
            data = container(22050, 1, [mono_packet(2, 0, pred, mono_body(2))])
            with self.assertRaises(EacsError):
                parse(data)

    def test_reject_stereo_step_index_out_of_range(self):
        for sl, sr in ((-1, 0), (0, 89)):
            pkt = stereo_packet(2, sl, sr, 10, -10, stereo_body(2))
            with self.assertRaises(EacsError):
                parse(container(44100, 2, [pkt]))

    def test_reject_stereo_predictor_out_of_range(self):
        for pl, pr in ((32768, 0), (0, -32769)):
            pkt = stereo_packet(2, 0, 0, pl, pr, stereo_body(2))
            with self.assertRaises(EacsError):
                parse(container(44100, 2, [pkt]))

    def test_reject_mono_sample_count_zero_or_negative(self):
        for coded in (0, -1):
            data = container(22050, 1, [mono_packet(coded, 0, 0, mono_body(4))])
            with self.assertRaises(EacsError):
                parse(data)

    def test_reject_mono_sample_count_above_capacity(self):
        body = mono_body(4)  # capacity 4 samples
        data = container(22050, 1, [mono_packet(5, 0, 0, body)])
        with self.assertRaises(EacsError):
            parse(data)

    def test_reject_stereo_sample_count_above_capacity(self):
        body = stereo_body(2)  # capacity 2 frames
        pkt = stereo_packet(3, 0, 0, 0, 0, body)
        with self.assertRaises(EacsError):
            parse(container(44100, 2, [pkt]))

    def test_boundary_state_values_are_accepted(self):
        data = container(22050, 1, [mono_packet(2, 88, -32768, mono_body(2))])
        res = parse(data)
        self.assertEqual(res["samples"], 2)


class TestTrimmingAndStateReload(unittest.TestCase):
    def test_mono_packet_is_trimmed_to_declared_count(self):
        body = mono_body(8)  # 4 bytes -> 8 samples capacity
        full = container(22050, 1, [mono_packet(8, 3, 100, body)])
        trimmed = container(22050, 1, [mono_packet(3, 3, 100, body)])
        full_res = parse(full)
        trim_res = parse(trimmed)
        self.assertEqual(full_res["samples"], 8)
        self.assertEqual(trim_res["samples"], 3)
        self.assertEqual(trim_res["first_samples"],
                         full_res["first_samples"][:3])

    def test_mono_odd_declared_count(self):
        body = mono_body(4)  # capacity 4
        res = parse(container(22050, 1, [mono_packet(3, 0, 0, body)]))
        self.assertEqual(res["samples"], 3)

    def test_stereo_packet_is_trimmed_to_declared_count(self):
        body = stereo_body(6)  # 6 frames capacity
        full = container(44100, 2,
                         [stereo_packet(6, 2, 4, 50, -50, body)])
        trimmed = container(44100, 2,
                            [stereo_packet(2, 2, 4, 50, -50, body)])
        full_res = parse(full)
        trim_res = parse(trimmed)
        self.assertEqual(full_res["samples"], 6)
        self.assertEqual(trim_res["samples"], 2)
        self.assertEqual(trim_res["first_samples"],
                         full_res["first_samples"][:4])

    def test_mono_each_packet_reloads_its_own_state(self):
        # Two packets with different initial state decode the same body
        # differently, proving state is reset per packet rather than carried.
        body = mono_body(4)
        p1 = mono_packet(4, 0, 1000, body)
        p2 = mono_packet(4, 5, -1000, body)
        res = parse(container(22050, 1, [p1, p2]))
        alone_1 = parse(container(22050, 1, [p1]))
        alone_2 = parse(container(22050, 1, [p2]))
        self.assertEqual(res["packets"], 2)
        self.assertEqual(res["samples"], 8)
        self.assertNotEqual(alone_1["first_samples"], alone_2["first_samples"])
        # Re-decoding the combined stream must equal the two independent
        # packets concatenated, i.e. state was reloaded for packet two.
        combined = self._decode_mono([p1, p2])
        self.assertEqual(combined,
                         alone_1["first_samples"] + alone_2["first_samples"])

    @staticmethod
    def _decode_mono(packets):
        from eacskit.eacs import _expand
        out = []
        for pkt in packets:
            coded, step, pred = struct.unpack_from("<iii", pkt, 0)
            state = [pred, step]
            produced = 0
            for byte in pkt[12:]:
                out.append(_expand(state, byte >> 4))
                produced += 1
                if produced == coded:
                    break
                out.append(_expand(state, byte & 0x0F))
                produced += 1
                if produced == coded:
                    break
        return out

    def test_stereo_each_packet_reloads_its_own_state(self):
        body = stereo_body(4)
        p1 = stereo_packet(4, 1, 2, 200, -200, body)
        p2 = stereo_packet(4, 7, 3, -800, 800, body)
        res = parse(container(44100, 2, [p1, p2]))
        alone_1 = parse(container(44100, 2, [p1]))
        alone_2 = parse(container(44100, 2, [p2]))
        self.assertEqual(res["samples"], 8)
        self.assertNotEqual(alone_1["first_samples"], alone_2["first_samples"])
        combined = self._decode_stereo([p1, p2])
        self.assertEqual(combined,
                         alone_1["first_samples"] + alone_2["first_samples"])

    @staticmethod
    def _decode_stereo(packets):
        from eacskit.eacs import _expand
        out = []
        for pkt in packets:
            coded, sl, sr, pl, pr = struct.unpack_from("<5i", pkt, 0)
            state_l = [pl, sl]
            state_r = [pr, sr]
            for frame, byte in enumerate(pkt[20:]):
                if frame == coded:
                    break
                out.append(_expand(state_l, byte >> 4))
                out.append(_expand(state_r, byte & 0x0F))
        return out

    def test_stereo_channels_keep_independent_state(self):
        # Identical nibble streams but different initial state per channel
        # must produce different left/right outputs.
        body = bytes(0x12 for _ in range(4))
        pkt = stereo_packet(4, 0, 6, 0, 0, body)
        res = parse(container(44100, 2, [pkt]))
        left = res["first_samples"][0::2]
        right = res["first_samples"][1::2]
        self.assertEqual(len(left), 4)
        self.assertEqual(len(right), 4)
        self.assertNotEqual(left, right)

    def test_multi_packet_output_fields(self):
        packets = [
            mono_packet(6, 2, 10, mono_body(6)),
            mono_packet(4, 4, -20, mono_body(4)),
        ]
        res = parse(container(8000, 1, packets))
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["sample_rate"], 8000)
        self.assertEqual(res["packets"], 2)
        self.assertEqual(res["samples"], 10)
        self.assertEqual(res["duration"], round(10 / 8000, 6))
        self.assertEqual(len(res["first_samples"]), 8)
        pcm = struct.pack("<10h", *[
            res["first_samples"][i] if i < 8 else 0 for i in range(10)])
        self.assertEqual(len(pcm), 20)


if __name__ == "__main__":
    unittest.main()
