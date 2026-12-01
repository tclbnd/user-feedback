import json
import struct
import subprocess
import sys
import unittest
import zlib
from pathlib import Path

from dat4kit.dat4 import (
    INDEX_TABLE,
    STEP_TABLE,
    Dat4Error,
    parse,
)

ROOT = Path(__file__).resolve().parent.parent
EX_DIR = ROOT / "examples"


def reference_decode_block(block: bytes) -> list[int]:
    """Independent Layout-B ADPCM_IMA_DAT4 decoder for one 32-byte block."""
    predictor, step_index = struct.unpack_from("<hH", block, 0)
    idx = step_index % 89
    out: list[int] = []
    for byte in block[4:32]:
        for nibble in (byte & 0x0F, byte >> 4):
            step = STEP_TABLE[idx]
            diff = ((2 * (nibble & 7) + 1) * step) >> 3
            if nibble & 8:
                predictor -= diff
            else:
                predictor += diff
            predictor = max(-32768, min(32767, predictor))
            idx = max(0, min(88, idx + INDEX_TABLE[nibble & 0x0F]))
            out.append(predictor)
    assert len(out) == 56
    return out


def build_dat4(sample_rate=32000, channels=2, reserved=0, block_count=1,
               groups=None, trailing=b""):
    header = b"DAT4AUD0" + struct.pack(
        "<HBBI", sample_rate, channels, reserved, block_count
    )
    if groups is None:
        groups = []
        for _ in range(block_count):
            group = b""
            for ch in range(channels):
                state = struct.pack("<hH", 1000 + ch * 137, (ch * 7 + 3) % 89)
                payload = bytes(((ch + 1) * 0x11 + i * 0x1D) & 0xFF
                                for i in range(28))
                group += state + payload
            groups.append(group)
    return header + b"".join(groups) + trailing


class TestDat4Examples(unittest.TestCase):
    def test_examples_parse(self):
        files = sorted(EX_DIR.glob("*.dat4"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertGreaterEqual(res["channels"], 1)
            self.assertGreater(res["sample_rate"], 0)
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)
            self.assertEqual(res["crc32"], res["crc32"].lower())

    def test_mono_example_exact_output(self):
        res = parse((EX_DIR / "dat4_mono.dat4").read_bytes())
        self.assertEqual(res, {
            "channels": 1,
            "sample_rate": 32000,
            "blocks": 1,
            "samples": 56,
            "duration": 0.00175,
            "peak": 32768,
            "first_samples": [13340, 13352, 13353, 13372,
                              13344, 13402, 13361, 13339],
            "crc32": "16eafea8",
        })

    def test_stereo_example_exact_output_and_separation(self):
        data = (EX_DIR / "dat4_stereo.dat4").read_bytes()
        res = parse(data)
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["sample_rate"], 44100)
        self.assertEqual(res["blocks"], 2)
        self.assertEqual(res["samples"], 112)
        self.assertEqual(res["duration"], 0.00254)
        self.assertEqual(res["peak"], 32768)
        # Frame-by-frame interleaving of the two independent channel blocks.
        self.assertEqual(res["first_samples"], [
            510, 1270, 500, 1272, 517, 1267, 487, 1275,
        ])
        self.assertEqual(res["crc32"], "9fa7cad4")

        # The interleaved CRC must equal a direct decode of every native
        # 32-byte per-channel block, in group/frame order.
        interleaved: list[int] = []
        pos = 16
        for _g in range(res["blocks"]):
            per_channel = []
            for _c in range(2):
                per_channel.append(reference_decode_block(data[pos:pos + 32]))
                pos += 32
            for frame in range(56):
                for c in range(2):
                    interleaved.append(per_channel[c][frame])
        pcm = struct.pack(f"<{len(interleaved)}h", *interleaved)
        self.assertEqual(f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}", res["crc32"])


class TestDat4ContainerValidation(unittest.TestCase):
    def test_reject_bad_magic(self):
        with self.assertRaises(Dat4Error):
            parse(b"BADMAGIC" + b"\x00" * 16)

    def test_reject_short_header(self):
        with self.assertRaises(Dat4Error):
            parse(b"DAT4AUD0\x00\x00")

    def test_reject_non_bytes(self):
        with self.assertRaises(Dat4Error):
            parse("DAT4AUD0")

    def test_reject_zero_sample_rate(self):
        with self.assertRaises(Dat4Error):
            parse(b"DAT4AUD0" + struct.pack("<HBBI", 0, 1, 0, 0))

    def test_reject_unsupported_channels(self):
        for channels in (0, 7, 255):
            with self.subTest(channels=channels):
                blob = b"DAT4AUD0" + struct.pack(
                    "<HBBI", 44100, channels, 0, 1)
                with self.assertRaises(Dat4Error):
                    parse(blob)

    def test_reject_nonzero_reserved(self):
        blob = b"DAT4AUD0" + struct.pack("<HBBI", 44100, 2, 1, 1)
        blob += b"\x00" * 64
        with self.assertRaises(Dat4Error):
            parse(blob)

    def test_reject_truncated_payload(self):
        # Declares two groups (128 bytes for stereo) but supplies one.
        blob = b"DAT4AUD0" + struct.pack("<HBBI", 44100, 2, 0, 2)
        blob += b"\x00" * 64
        with self.assertRaises(Dat4Error):
            parse(blob)

    def test_reject_trailing_bytes(self):
        blob = build_dat4(channels=1, block_count=1) + b"\x00"
        with self.assertRaises(Dat4Error):
            parse(blob)

    def test_empty_block_count_is_valid_silence(self):
        res = parse(b"DAT4AUD0" + struct.pack("<HBBI", 48000, 3, 0, 0))
        self.assertEqual(res, {
            "channels": 3,
            "sample_rate": 48000,
            "blocks": 0,
            "samples": 0,
            "duration": 0.0,
            "peak": 0,
            "first_samples": [],
            "crc32": "00000000",
        })

    def test_bytearray_input_accepted(self):
        raw = (EX_DIR / "dat4_mono.dat4").read_bytes()
        self.assertEqual(parse(bytearray(raw))["crc32"], "16eafea8")


class TestDat4FramingMatrix(unittest.TestCase):
    def test_all_channel_counts_and_block_counts(self):
        for channels in range(1, 7):
            for block_count in range(1, 4):
                with self.subTest(channels=channels, blocks=block_count):
                    raw = build_dat4(channels=channels,
                                     block_count=block_count)
                    # Exact container boundary: header + groups, no slack.
                    self.assertEqual(
                        len(raw), 16 + block_count * 32 * channels)
                    res = parse(raw)
                    self.assertEqual(res["channels"], channels)
                    self.assertEqual(res["blocks"], block_count)
                    self.assertEqual(res["samples"], block_count * 56)
                    self.assertEqual(len(res["first_samples"]),
                                     min(8, block_count * 56 * channels))

                    # Independent Layout-B reference over every native block.
                    interleaved: list[int] = []
                    pos = 16
                    for _g in range(block_count):
                        per_channel = []
                        for _c in range(channels):
                            per_channel.append(
                                reference_decode_block(raw[pos:pos + 32]))
                            pos += 32
                        for frame in range(56):
                            for c in range(channels):
                                interleaved.append(per_channel[c][frame])
                    pcm = struct.pack(f"<{len(interleaved)}h", *interleaved)
                    self.assertEqual(
                        res["crc32"],
                        f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}")
                    self.assertEqual(res["peak"],
                                     max(abs(s) for s in interleaved))
                    self.assertEqual(res["first_samples"], interleaved[:8])

    def test_channels_do_not_cross_talk(self):
        # Two channels with disjoint, easily identifiable state/payload:
        # decode result of the stereo group must equal concatenation of
        # the two independent mono block decodes in interleaved order.
        ch0_block = struct.pack("<hH", 100, 0) + bytes(range(28))
        ch1_block = struct.pack("<hH", -200, 10) + bytes(
            0x80 ^ i for i in range(28))
        raw = b"DAT4AUD0" + struct.pack("<HBBI", 22050, 2, 0, 1)
        raw += ch0_block + ch1_block
        res = parse(raw)
        c0 = reference_decode_block(ch0_block)
        c1 = reference_decode_block(ch1_block)
        expected = [v for frame in range(56) for v in (c0[frame], c1[frame])]
        self.assertEqual(res["first_samples"], expected[:8])
        pcm = struct.pack("<112h", *expected)
        self.assertEqual(res["crc32"],
                         f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}")


class TestDat4InfoCLI(unittest.TestCase):
    def test_cli_reports_examples_as_json(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "dat4info.py"),
             str(EX_DIR / "dat4_mono.dat4"),
             str(EX_DIR / "dat4_stereo.dat4")],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(len(report), 2)
        for entry in report:
            self.assertNotIn("error", entry)
        by_file = {Path(e["file"]).name: e for e in report}
        self.assertEqual(by_file["dat4_mono.dat4"]["crc32"], "16eafea8")
        self.assertEqual(by_file["dat4_stereo.dat4"]["crc32"], "9fa7cad4")

    def test_cli_records_bad_file_as_error_entry(self):
        bad = ROOT / "examples" / "_tmp_bad.dat4"
        bad.write_bytes(b"not a dat4 file at all")
        try:
            proc = subprocess.run(
                [sys.executable, str(ROOT / "dat4info.py"), str(bad)],
                cwd=ROOT, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(len(report), 1)
            self.assertIn("error", report[0])
        finally:
            bad.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()

