import struct
import unittest
import zlib
from pathlib import Path

from astkit.ast import AFC_COEFS, AstError, parse


def build_ast(blocks, codec=0, channels=1, bit_depth=16, sample_rate=32000,
              total_samples=16, loop_flag=0, loop_start=0, loop_end=0,
              first_block_size=9, body_size=None):
    """Assemble a minimal STRM/BLCK stream from per-block channel payloads."""
    body = b"".join(
        b"BLCK" + struct.pack(">I", len(planes[0])) + bytes(24) + b"".join(planes)
        for planes in blocks
    )
    size = len(body) if body_size is None else body_size
    header = b"STRM" + struct.pack(
        ">IHHHHIIIII", size, codec, bit_depth, channels, loop_flag,
        sample_rate, total_samples, loop_start, loop_end, first_block_size,
    )
    return header.ljust(64, b"\x00") + body


def crc32_hex(samples):
    pcm = struct.pack(f"<{len(samples)}h", *samples)
    return f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}"


class TestAst(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.ast"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["codec"], ("adpcm_afc", "pcm_s16be_planar"))
            self.assertGreater(res["sample_rate"], 0)
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["streams"]), 1)
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(AstError):
            parse(b"NOPE" + b"\x00" * 64)

    def test_reject_non_bytes(self):
        for bogus in (None, "STRM", 123):
            with self.assertRaises(AstError):
                parse(bogus)

    def test_pcm_planar_stereo_reassembly(self):
        left = struct.pack(">4h", 100, -200, 300, -400)
        right = struct.pack(">4h", 1, 2, 3, 4)
        data = build_ast([[left, right]], codec=1, channels=2,
                         total_samples=4, first_block_size=8)
        res = parse(data)
        self.assertEqual(res["codec"], "pcm_s16be_planar")
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["samples"], 4)
        self.assertEqual(res["frames"], 1)
        self.assertEqual(res["first_samples"], [100, 1, -200, 2, 300, 3, -400, 4])
        self.assertEqual(res["peak"], 400)
        self.assertEqual(res["crc32"], crc32_hex([100, 1, -200, 2, 300, 3, -400, 4]))

    def test_pcm_trims_to_total_samples(self):
        payload = struct.pack(">8h", *range(8))
        data = build_ast([[payload]], codec=1, channels=1,
                         total_samples=5, first_block_size=16)
        res = parse(data)
        self.assertEqual(res["samples"], 5)
        self.assertEqual(res["first_samples"], [0, 1, 2, 3, 4])
        self.assertEqual(res["duration"], round(5 / 32000, 6))

    def test_afc_silent_blocks_decode_to_zero(self):
        data = build_ast([[bytes(9)], [bytes(9)]], codec=0, channels=1,
                         total_samples=32, first_block_size=9)
        res = parse(data)
        self.assertEqual(res["codec"], "adpcm_afc")
        self.assertEqual(res["frames"], 2)
        self.assertEqual(res["samples"], 32)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["crc32"], crc32_hex([0] * 32))

    def test_afc_single_nibble_impulse(self):
        # Header 0x00 selects coefficient pair 0 and shift 0; a lone 0x10
        # nibble therefore decodes to a single sample of +1.
        frame = bytes([0x00, 0x10]) + bytes(7)
        data = build_ast([[frame]], codec=0, total_samples=16,
                         first_block_size=9)
        res = parse(data)
        expected = [1] + [0] * 15
        self.assertEqual(res["first_samples"], expected[:8])
        self.assertEqual(res["crc32"], crc32_hex(expected))

    def test_afc_coefficient_history_spans_blocks(self):
        # Coefficient pair 4 (a1=4096, a2=-2048) makes each sample two more
        # than the previous one once seeded, so the predictor history must
        # carry from the first BLCK into the second: the ramp continues past
        # 16 instead of restarting at zero.
        impulse = bytes([0x04, 0x10]) + bytes(7)
        silence = bytes([0x04, 0x00]) + bytes(7)
        data = build_ast([[impulse], [silence]], codec=0, total_samples=32,
                         first_block_size=9)
        res = parse(data)
        expected = list(range(1, 33))
        self.assertEqual(res["crc32"], crc32_hex(expected))
        self.assertEqual(res["first_samples"], expected[:8])
        self.assertEqual(res["peak"], 32)
        self.assertEqual(res["frames"], 2)

    def test_afc_coefficient_table_is_16_entries(self):
        self.assertEqual(len(AFC_COEFS), 16)
        self.assertEqual(AFC_COEFS[0], (0, 0))
        self.assertEqual(AFC_COEFS[4], (4096, -2048))

    def test_multichannel_planes_are_interleaved(self):
        left = [bytes(18), bytes(9)]
        right = [bytes(18), bytes(9)]
        data = build_ast([[left[0], right[0]], [left[1], right[1]]],
                         codec=0, channels=2, total_samples=48,
                         first_block_size=18)
        res = parse(data)
        self.assertEqual(res["frames"], 2)
        self.assertEqual(res["samples"], 48)
        self.assertEqual(res["first_samples"], [0] * 8)
        self.assertEqual(len(res["streams"]), 1)
        self.assertEqual(res["streams"][0]["blocks"], 2)

    def test_loop_metadata_reported(self):
        data = build_ast([[bytes(9)]], codec=0, total_samples=16,
                         loop_flag=0xFFFF, loop_start=4, loop_end=12)
        res = parse(data)
        self.assertTrue(res["looped"])
        self.assertEqual(res["loop_start"], 4)
        self.assertEqual(res["loop_end"], 12)

    def test_rejects_invalid_headers_and_chunks(self):
        payload = bytes(9)
        good = b"BLCK" + struct.pack(">I", 9) + bytes(24) + payload
        cases = {
            "bit depth": build_ast([[payload]], bit_depth=8),
            "codec": build_ast([[payload]], codec=7),
            "channels": build_ast([[payload]], channels=7),
            "sample rate": build_ast([[payload]], sample_rate=0),
            "first block size": build_ast([[payload]], first_block_size=5),
            "body too long": build_ast([[payload]], body_size=999),
            "body too short": build_ast([[payload]], body_size=30),
            "truncated body": build_ast([[payload]])[:-4],
            "unknown chunk": build_ast([]) + b"JUNK" + bytes(28),
            "zero block": build_ast([]) + b"BLCK" + struct.pack(">I", 0) + bytes(24),
            "unaligned block": build_ast([]) + b"BLCK" + struct.pack(">I", 5) + bytes(24) + bytes(5),
            "truncated block": build_ast([]) + b"BLCK" + bytes(10),
            "insufficient samples": build_ast([[payload]], total_samples=17),
            "loop order": build_ast([[payload]], total_samples=16,
                                    loop_flag=0xFFFF, loop_start=10, loop_end=5),
            "loop range": build_ast([[payload]], total_samples=16,
                                    loop_flag=0xFFFF, loop_start=0, loop_end=99),
            "loop empty": build_ast([[payload]], total_samples=16,
                                    loop_flag=0xFFFF, loop_start=0, loop_end=0),
        }
        # Sanity: the untampered block parses.
        self.assertEqual(parse(build_ast([[payload]]) + b"")["samples"], 16)
        for name, data in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(AstError):
                    parse(data)
        self.assertTrue(good.endswith(payload))


if __name__ == "__main__":
    unittest.main()
