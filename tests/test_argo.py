import json
import struct
import subprocess
import sys
import unittest
import zlib
from pathlib import Path

from argokit.argo import ARGO_BLOCK_SAMPLES, ArgoError, _decode_channel_block, parse

ROOT = Path(__file__).resolve().parent.parent
EX_DIR = ROOT / "examples"


def argo_container(channels, sample_rate, packets, flags=0, packet_count=None):
    """Build an ARGOADPC container from a list of raw packet byte strings."""
    count = len(packets) if packet_count is None else packet_count
    header = b"ARGOADPC" + struct.pack("<HBBI", sample_rate, channels, flags, count)
    body = b"".join(struct.pack("<I", len(pkt)) + pkt for pkt in packets)
    return header + body


def channel_block(control, data):
    """Build one 17-byte per-channel ARGO block (control + 16 data bytes)."""
    assert len(data) == 16
    return bytes([control]) + data


def pcm_crc(samples):
    return f"{zlib.crc32(struct.pack(f'<{len(samples)}h', *samples)) & 0xFFFFFFFF:08x}"


def first_order_ramp_pairs():
    """[1,1,2,2,...,16,16] (32 samples from 0x10-filled data, shift 0)."""
    return [(k // 2 + 1) for k in range(ARGO_BLOCK_SAMPLES)]


class TestExampleFiles(unittest.TestCase):
    def test_examples_parse(self):
        files = sorted(EX_DIR.glob("*.argo"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)
            self.assertEqual(res["duration"], round(res["samples"] / res["sample_rate"], 6))

    def test_mono_example_reference_values(self):
        res = parse((EX_DIR / "argo_mono.argo").read_bytes())
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["sample_rate"], 22050)
        self.assertEqual(res["packets"], 1)
        self.assertEqual(res["blocks"], 2)
        self.assertEqual(res["samples"], 64)
        self.assertEqual(res["duration"], 0.002902)
        self.assertEqual(res["peak"], 1408)
        # High-nibble-first decode of the crafted 1..7,-8..0 ramp with
        # shift 4 (block 0) and the persisted first-order predictor.
        self.assertEqual(
            res["first_samples"], [16, 48, 96, 160, 240, 336, 448, 320]
        )
        self.assertEqual(res["crc32"], "e18901e7")

    def test_stereo_example_reference_values(self):
        res = parse((EX_DIR / "argo_stereo.argo").read_bytes())
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["sample_rate"], 44100)
        self.assertEqual(res["packets"], 1)
        self.assertEqual(res["blocks"], 2)
        self.assertEqual(res["samples"], 64)  # per channel: 2 blocks * 32
        self.assertEqual(res["duration"], 0.001451)
        self.assertEqual(res["peak"], 1280)
        # Interleaved L0,R0,L1,R1,... from the contiguous 17-byte chunks.
        self.assertEqual(
            res["first_samples"], [8, -16, 24, -48, 48, -96, 80, -160]
        )
        self.assertEqual(res["crc32"], "0733ba51")

    def test_reject_bad_magic(self):
        with self.assertRaises(ArgoError):
            parse(b"BADMAGIC" + b"\x00" * 16)


class TestNibbleOrderAndShift(unittest.TestCase):
    def test_high_nibble_is_decoded_first(self):
        # ctrl 0x00: shift 0, first-order predictor.  First data byte 0x12
        # carries high nibble 1 then low nibble 2 -> samples 1 then 3.
        block = channel_block(0x00, bytes([0x12]) + b"\x00" * 15)
        state = [0, 0]
        out = _decode_channel_block(block, state)
        self.assertEqual(out[0], 1)   # low-nibble-first would give 2
        self.assertEqual(out[:2], [1, 3])
        self.assertEqual(out[2:], [3] * 30)

    def test_control_shift_conversion(self):
        # ctrl 0x10 -> shift = 1.  Byte 0x12 gives deltas (1 << 1)=2 and
        # (2 << 1)=4; accumulation from zero yields 2, 6, then 12, 20
        # once byte 0x34 (nibbles 3,4 -> deltas 6,8) is processed.
        block = channel_block(0x10, bytes([0x12, 0x34]) + b"\x00" * 14)
        state = [0, 0]
        out = _decode_channel_block(block, state)
        self.assertEqual(out[:4], [2, 6, 12, 20])
        self.assertEqual(out[4:], [20] * 28)

        res = parse(argo_container(1, 8000, [block]))
        self.assertEqual(res["first_samples"], [2, 6, 12, 20, 20, 20, 20, 20])
        self.assertEqual(res["peak"], 20)
        self.assertEqual(res["crc32"], "d7b84a76")
        self.assertEqual(res["crc32"], pcm_crc(out))


class TestFilterSwitchAndHistory(unittest.TestCase):
    """First/second-order predictor switching and cross-block history."""

    def _switch_blocks(self):
        # Block A: order 0, data 0x10*15 + 0x01.  Its 32 outputs are
        # [1,1,2,2,...,15,15,15,16], leaving state (sample1=16, sample2=15)
        # with a genuine upward trend at the block boundary.
        block_a = channel_block(0x00, b"\x10" * 15 + b"\x01")
        # Block B: control 0x01 selects the second-order predictor and all
        # nibbles are zero, so with the persisted history it produces the
        # arithmetic ramp 17,18,...,48 (a reset state would yield zeros).
        block_b = channel_block(0x01, b"\x00" * 16)
        expected_a = [(k // 2 + 1) for k in range(30)] + [15, 16]
        expected_b = list(range(17, 49))
        return block_a, block_b, expected_a, expected_b

    def test_second_order_block_continues_history(self):
        block_a, block_b, exp_a, exp_b = self._switch_blocks()
        state = [0, 0]
        got_a = _decode_channel_block(block_a, state)
        got_b = _decode_channel_block(block_b, state)
        self.assertEqual(got_a, exp_a)
        self.assertEqual(got_b, exp_b)
        self.assertEqual(state, [48, 47])

    def test_filter_switch_across_blocks_in_one_packet(self):
        block_a, block_b, exp_a, exp_b = self._switch_blocks()
        res = parse(argo_container(1, 8000, [block_a + block_b]))
        self.assertEqual(res["packets"], 1)
        self.assertEqual(res["blocks"], 2)
        self.assertEqual(res["samples"], 64)
        self.assertEqual(res["first_samples"], [1, 1, 2, 2, 3, 3, 4, 4])
        self.assertEqual(res["peak"], 48)
        self.assertEqual(res["crc32"], pcm_crc(exp_a + exp_b))
        self.assertEqual(res["crc32"], "26f20e05")

    def test_history_persists_across_packets(self):
        block_a, block_b, _exp_a, _exp_b = self._switch_blocks()
        # Same two blocks but each in its own framed packet.
        res = parse(argo_container(1, 8000, [block_a, block_b]))
        self.assertEqual(res["packets"], 2)
        self.assertEqual(res["blocks"], 2)
        self.assertEqual(res["peak"], 48)
        # Identical PCM to the single-packet grouping proves the predictor
        # state is not reset at packet boundaries.
        self.assertEqual(res["crc32"], "26f20e05")


class TestStereoLayout(unittest.TestCase):
    def test_stereo_uses_contiguous_channel_blocks_and_interleaves(self):
        left = channel_block(0x00, b"\x10" * 16)   # [1,1,2,2,...,16,16]
        right = channel_block(0x00, b"\x20" * 16)  # [2,2,4,4,...,32,32]
        res = parse(argo_container(2, 44100, [left + right]))
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["blocks"], 1)
        self.assertEqual(res["samples"], ARGO_BLOCK_SAMPLES)  # per channel
        self.assertEqual(res["first_samples"], [1, 2, 1, 2, 2, 4, 2, 4])
        self.assertEqual(res["peak"], 32)

        exp_l = first_order_ramp_pairs()
        exp_r = [(k // 2 + 1) * 2 for k in range(ARGO_BLOCK_SAMPLES)]
        interleaved = []
        for i in range(ARGO_BLOCK_SAMPLES):
            interleaved.append(exp_l[i])
            interleaved.append(exp_r[i])
        self.assertEqual(res["crc32"], pcm_crc(interleaved))
        self.assertEqual(res["crc32"], "f90e6cb3")

    def test_stereo_filter_switch_and_independent_channel_history(self):
        # Two stereo blocks: the left channel switches to the second-order
        # predictor in block 1 while the right channel stays first-order.
        left0 = channel_block(0x00, b"\x10" * 15 + b"\x01")  # ends [16,15]
        right0 = channel_block(0x00, b"\x10" * 16)            # ends [16,16]
        left1 = channel_block(0x01, b"\x00" * 16)            # -> 17..48
        right1 = channel_block(0x00, b"\x00" * 16)           # holds 16
        packet = left0 + right0 + left1 + right1
        res = parse(argo_container(2, 44100, [packet]))
        self.assertEqual(res["blocks"], 2)
        self.assertEqual(res["samples"], 64)
        self.assertEqual(res["first_samples"], [1, 1, 1, 1, 2, 2, 2, 2])
        self.assertEqual(res["peak"], 48)
        self.assertEqual(res["crc32"], "0c2e1e49")


class TestContainerValidation(unittest.TestCase):
    def assert_rejected(self, data):
        with self.assertRaises(ArgoError):
            parse(data)

    def test_reject_bad_magic(self):
        self.assert_rejected(b"BADMAGIC" + b"\x00" * 16)

    def test_reject_truncated_header(self):
        self.assert_rejected(b"ARGOADPC")
        self.assert_rejected(b"ARGOADPC" + b"\x00" * 7)  # 15 bytes total
        self.assert_rejected(b"")

    def test_reject_zero_sample_rate(self):
        self.assert_rejected(b"ARGOADPC" + struct.pack("<HBBI", 0, 1, 0, 0))

    def test_reject_unsupported_channels(self):
        self.assert_rejected(b"ARGOADPC" + struct.pack("<HBBI", 8000, 0, 0, 0))
        self.assert_rejected(b"ARGOADPC" + struct.pack("<HBBI", 8000, 3, 0, 0))
        self.assert_rejected(b"ARGOADPC" + struct.pack("<HBBI", 8000, 255, 0, 0))

    def test_reject_nonzero_flags(self):
        self.assert_rejected(b"ARGOADPC" + struct.pack("<HBBI", 8000, 1, 1, 0))
        self.assert_rejected(b"ARGOADPC" + struct.pack("<HBBI", 8000, 2, 0x80, 0))

    def test_reject_misaligned_mono_packet(self):
        payload = b"\x00" * 18  # 18 is not a multiple of 17
        data = (
            b"ARGOADPC"
            + struct.pack("<HBBI", 8000, 1, 0, 1)
            + struct.pack("<I", len(payload))
            + payload
        )
        self.assert_rejected(data)

    def test_reject_misaligned_stereo_packet(self):
        payload = b"\x00" * 33  # 33 is not a multiple of 34
        data = (
            b"ARGOADPC"
            + struct.pack("<HBBI", 8000, 2, 0, 1)
            + struct.pack("<I", len(payload))
            + payload
        )
        self.assert_rejected(data)

    def test_reject_truncated_length_prefix(self):
        data = b"ARGOADPC" + struct.pack("<HBBI", 8000, 1, 0, 1) + b"\x00\x00"
        self.assert_rejected(data)

    def test_reject_truncated_payload(self):
        data = (
            b"ARGOADPC"
            + struct.pack("<HBBI", 8000, 1, 0, 1)
            + struct.pack("<I", 100)
            + b"\x00" * 10
        )
        self.assert_rejected(data)

    def test_reject_trailing_bytes(self):
        # Declares zero packets but carries extra bytes.
        self.assert_rejected(
            b"ARGOADPC" + struct.pack("<HBBI", 8000, 1, 0, 0) + b"\x00\x00\x00"
        )
        # Well-formed packet followed by an unexpected trailing byte.
        data = argo_container(1, 8000, [channel_block(0x00, b"\x00" * 16)]) + b"\x00"
        self.assert_rejected(data)

    def test_empty_packet_is_valid(self):
        res = parse(argo_container(1, 8000, [b""]))
        self.assertEqual(res["packets"], 1)
        self.assertEqual(res["blocks"], 0)
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["duration"], 0.0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["crc32"], "00000000")

    def test_bytearray_input_accepted(self):
        data = argo_container(1, 8000, [channel_block(0x00, b"\x00" * 16)])
        self.assertEqual(parse(bytearray(data))["crc32"], parse(data)["crc32"])

    def test_non_bytes_input_rejected(self):
        with self.assertRaises(ArgoError):
            parse("not bytes")  # type: ignore[arg-type]


class TestArgoInfoCLI(unittest.TestCase):
    def test_cli_reviews_sample_files(self):
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "argoinfo.py"),
                str(EX_DIR / "argo_mono.argo"),
                str(EX_DIR / "argo_stereo.argo"),
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 2)
        by_name = {Path(item["file"]).name: item for item in reports}
        self.assertNotIn("error", by_name["argo_mono.argo"])
        self.assertNotIn("error", by_name["argo_stereo.argo"])
        self.assertEqual(by_name["argo_mono.argo"]["crc32"], "e18901e7")
        self.assertEqual(by_name["argo_stereo.argo"]["crc32"], "0733ba51")

    def test_cli_reports_missing_file_as_error_json(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "argoinfo.py"), str(ROOT / "missing.argo")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        self.assertIn("error", reports[0])


if __name__ == "__main__":
    unittest.main()
