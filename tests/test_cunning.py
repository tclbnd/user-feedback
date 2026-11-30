import struct
import unittest
import zlib
from pathlib import Path

from cunningkit.cunning import CunningError, parse, STEP_TABLE, _decode_nibble


def _encode_nibble(sample, predictor, index):
    """Minimal standard IMA-ADPCM encoder kept in lock-step with the decoder."""
    step = STEP_TABLE[index]
    delta = sample - predictor
    nibble = 8 if delta < 0 else 0
    if delta < 0:
        delta = -delta
    mask = 4
    tmp = step
    while mask:
        if delta >= tmp:
            nibble |= mask
            delta -= tmp
        tmp >>= 1
        mask >>= 1
    predictor, index = _decode_nibble(nibble, predictor, index)
    return nibble, predictor, index


def _encode_payload(samples, predictor, index):
    nibbles = []
    for sample in samples:
        nibble, predictor, index = _encode_nibble(sample, predictor, index)
        nibbles.append(nibble)
    if len(nibbles) % 2:
        nibbles.append(0)
    payload = bytes(
        nibbles[i] | (nibbles[i + 1] << 4)
        for i in range(0, len(nibbles), 2)
    )
    return payload, predictor, index


def _state_header(predictor, index):
    return struct.pack("<hBB", predictor, index, 0)


def _container(channels, reset, sample_rate, packets):
    out = b"CUNG" + struct.pack("<HHII", channels, reset, sample_rate, len(packets))
    for packet in packets:
        out += struct.pack("<I", len(packet)) + packet
    return out


def _decode_payload(payload, predictor, index):
    out = []
    for byte in payload:
        predictor, index = _decode_nibble(byte & 0x0F, predictor, index)
        out.append(predictor)
        predictor, index = _decode_nibble(byte >> 4, predictor, index)
        out.append(predictor)
    return out


class TestCunning(unittest.TestCase):
    def test_examples_basic(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        for path in sorted(ex_dir.glob("*.cung")):
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertIn("crc32", res)

    def test_reject_bad_magic(self):
        with self.assertRaises(CunningError):
            parse(b"NOPE" + b"\x00" * 16)

    def test_mono_decodes_and_checksums(self):
        samples = [(-1) ** i * (500 + i * 250) for i in range(32)]
        payload, _, _ = _encode_payload(samples, 0, 10)
        stream = _container(1, 1, 8000, [_state_header(0, 10) + payload])
        res = parse(stream)

        expected = _decode_payload(payload, 0, 10)
        raw = struct.pack("<%dh" % len(expected), *expected)
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["packets"], 1)
        self.assertEqual(res["samples"], 32)
        self.assertEqual(res["first_samples"], expected[:8])
        self.assertEqual(res["peak"], max(abs(v) for v in expected))
        self.assertEqual(res["duration"], round(32 / 8000, 6))
        self.assertEqual(res["crc32"], f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}")

    def test_state_continues_across_packets(self):
        first = [1000 + i * 300 for i in range(16)]
        second = [-5000 + i * 200 for i in range(16)]
        payload1, pred1, idx1 = _encode_payload(first, 0, 5)
        payload2, _, _ = _encode_payload(second, pred1, idx1)

        # reset=0: the second header lies about the state and must be ignored.
        packets = [
            _state_header(0, 5) + payload1,
            _state_header(12345, 40) + payload2,
        ]
        res = parse(_container(1, 0, 8000, packets))

        expected = _decode_payload(payload1, 0, 5)
        expected += _decode_payload(payload2, pred1, idx1)
        raw = struct.pack("<%dh" % len(expected), *expected)
        self.assertEqual(res["samples"], 32)
        self.assertEqual(res["first_samples"], expected[:8])
        self.assertEqual(res["crc32"], f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}")

    def test_reset_per_packet_restarts_state(self):
        first = [1000 + i * 300 for i in range(16)]
        second = [-5000 + i * 200 for i in range(16)]
        payload1, _, _ = _encode_payload(first, 0, 5)
        payload2, _, _ = _encode_payload(second, 12345, 40)
        packets = [
            _state_header(0, 5) + payload1,
            _state_header(12345, 40) + payload2,
        ]
        res = parse(_container(1, 1, 8000, packets))

        expected = _decode_payload(payload1, 0, 5)
        expected += _decode_payload(payload2, 12345, 40)
        raw = struct.pack("<%dh" % len(expected), *expected)
        self.assertEqual(res["crc32"], f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}")

    def test_stereo_planar_interleaving(self):
        left = [2000 + i * 400 for i in range(16)]
        right = [-3000 - i * 350 for i in range(16)]
        payload_l, _, _ = _encode_payload(left, 100, 10)
        payload_r, _, _ = _encode_payload(right, -200, 20)
        packet = (_state_header(100, 10) + payload_l) + (
            _state_header(-200, 20) + payload_r
        )
        res = parse(_container(2, 1, 44100, [packet]))

        decoded_l = _decode_payload(payload_l, 100, 10)
        decoded_r = _decode_payload(payload_r, -200, 20)
        interleaved = [v for pair in zip(decoded_l, decoded_r) for v in pair]
        raw = struct.pack("<%dh" % len(interleaved), *interleaved)
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["samples"], 16)
        self.assertEqual(res["first_samples"], interleaved[:8])
        self.assertEqual(res["peak"], max(abs(v) for v in interleaved))
        self.assertEqual(res["crc32"], f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}")

    def test_empty_stream(self):
        res = parse(_container(1, 0, 8000, []))
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["duration"], 0.0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["crc32"], f"{zlib.crc32(b'') & 0xFFFFFFFF:08x}")

    def test_reject_malformed_streams(self):
        cases = {
            "short header": b"CUNG" + b"\x00" * 5,
            "bad channels": b"CUNG" + struct.pack("<HHII", 3, 0, 8000, 0),
            "bad reset flag": b"CUNG" + struct.pack("<HHII", 1, 9, 8000, 0),
            "zero sample rate": b"CUNG" + struct.pack("<HHII", 1, 0, 0, 0),
            "truncated length prefix": _container(1, 0, 8000, []) + b"\x10\x00",
            "empty packet": b"CUNG"
            + struct.pack("<HHII", 1, 0, 8000, 1)
            + struct.pack("<I", 0),
            "odd stereo packet": b"CUNG"
            + struct.pack("<HHII", 2, 0, 8000, 1)
            + struct.pack("<I", 9)
            + b"\x00" * 9,
            "stereo packet below state size": b"CUNG"
            + struct.pack("<HHII", 2, 0, 8000, 1)
            + struct.pack("<I", 4)
            + b"\x00" * 4,
            "trailing bytes": _container(
                1, 1, 8000, [_state_header(0, 0) + b"\x00" * 4]
            )
            + b"\x00",
        }
        for label, stream in cases.items():
            with self.subTest(label=label):
                with self.assertRaises(CunningError):
                    parse(stream)

    def test_reject_non_bytes(self):
        with self.assertRaises(CunningError):
            parse("CUNG" + "\x00" * 12)


if __name__ == "__main__":
    unittest.main()
