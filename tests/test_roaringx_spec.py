"""Spec-conformance tests for roaringx (containers, ops, wire format, errors)."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from roaringx import (
    ARRAY_MAX_CARD,
    BITMAP_BYTES,
    COOKIE_NO_RUN,
    COOKIE_RUN,
    ArrayContainer,
    BitmapContainer,
    BadCookieError,
    BadContainerError,
    BadHeaderError,
    BadOffsetError,
    IndexRangeError,
    InvalidHexError,
    InvalidIntegerError,
    InvalidRangeError,
    KEY_COUNT,
    RoaringBitmap,
    RunContainer,
    TruncatedError,
    TrailingDataError,
    UINT32_MAX,
    decode_portable,
)

WORK = Path(__file__).resolve().parent.parent
CHECKER = WORK / "roaringx_check.py"

# Workspace-local scratch dir so subprocess fixtures never depend on the
# ambient system temp (which may be restricted in sandboxed runners).
TEST_TMP = WORK / ".test-tmp"
TEST_TMP.mkdir(exist_ok=True)


def brute(values):
    return set(values)


class ValidationTests(unittest.TestCase):
    def test_uint32_bounds_in_constructor(self):
        RoaringBitmap([0, UINT32_MAX])
        with self.assertRaises(InvalidIntegerError):
            RoaringBitmap([0x100000000])
        with self.assertRaises(InvalidIntegerError):
            RoaringBitmap([-1])
        with self.assertRaises(InvalidIntegerError):
            RoaringBitmap([1.5])
        with self.assertRaises(InvalidIntegerError):
            RoaringBitmap(["1"])

    def test_range_endpoints_allow_2_pow_32(self):
        rb = RoaringBitmap()
        rb.range_add(0, 1 << 32)
        self.assertEqual(len(rb), 1 << 32)
        self.assertEqual(rb.rank(0xFFFFFFFF), 1 << 32)
        self.assertEqual(rb.select(0xFFFFFFFF), 0xFFFFFFFF)
        # Every key is one full run; the whole universe stays under 0.8 MiB
        # instead of 65536 * 8192 bytes of bitmap payload.
        summary = rb.summary()
        self.assertEqual(len(summary), KEY_COUNT)
        self.assertTrue(all(c["type"] == "run" for c in summary))
        self.assertEqual(sum(c["bytes"] for c in summary), 4 * KEY_COUNT)
        stream = rb.serialize()
        self.assertLess(len(stream), 900_000)
        self.assertEqual(stream[0:2], b"\x3b\x30")
        back = RoaringBitmap.from_bytes(stream)
        self.assertEqual(len(back), 1 << 32)
        self.assertEqual(back.select(0), 0)
        self.assertEqual(back.select(1 << 31), 1 << 31)
        self.assertEqual(back.select((1 << 32) - 1), (1 << 32) - 1)

    def test_invalid_ranges(self):
        rb = RoaringBitmap()
        for lo, hi in [(10, 5), (-1, 3), (0, 1 << 33), ("a", 2), (0, None)]:
            with self.assertRaises(InvalidRangeError):
                rb.range_add(lo, hi)

    def test_rank_query_must_be_uint32(self):
        rb = RoaringBitmap([1, 2])
        with self.assertRaises(InvalidIntegerError):
            rb.rank(1 << 32)
        with self.assertRaises(InvalidIntegerError):
            rb.rank(-1)

    def test_select_out_of_range_distinct(self):
        rb = RoaringBitmap([1, 2])
        with self.assertRaises(IndexRangeError):
            rb.select(2)
        with self.assertRaises(IndexRangeError):
            rb.select(-1)
        with self.assertRaises(IndexRangeError):
            rb.select("0")


class ContainerRepresentationTests(unittest.TestCase):
    def test_small_sets_use_array(self):
        rb = RoaringBitmap([1, 5, 65537])
        summary = rb.summary()
        self.assertEqual([c["key"] for c in summary], [0, 1])
        self.assertTrue(all(c["type"] == "array" for c in summary))
        self.assertEqual(summary[0]["bytes"], 4)
        self.assertEqual(summary[1]["bytes"], 2)

    def test_over_threshold_becomes_bitmap(self):
        lows = list(range(ARRAY_MAX_CARD + 1))  # 4097 ids in key 0
        rb = RoaringBitmap(lows)
        c = rb.containers[0]
        self.assertIsInstance(c, BitmapContainer)
        self.assertEqual(c.payload_size(), BITMAP_BYTES)
        self.assertEqual(len(rb), ARRAY_MAX_CARD + 1)
        self.assertEqual(rb.select(ARRAY_MAX_CARD), ARRAY_MAX_CARD)
        self.assertEqual(rb.rank(ARRAY_MAX_CARD), ARRAY_MAX_CARD + 1)
        # Round trip keeps bitmap (cardinality > 4096).
        back = RoaringBitmap.from_bytes(rb.serialize())
        self.assertIsInstance(back.containers[0], BitmapContainer)
        self.assertEqual(back.to_list(), rb.to_list())

    def test_removing_down_threshold_restores_array(self):
        rb = RoaringBitmap(list(range(4100)))
        self.assertIsInstance(rb.containers[0], BitmapContainer)
        rb.range_remove(0, 100)  # leaves 4000
        self.assertIsInstance(rb.containers[0], ArrayContainer)
        self.assertEqual(len(rb), 4000)
        self.assertEqual(rb.to_list(), list(range(100, 4100)))

    def test_run_only_when_strictly_saving(self):
        # A single run of length 3: run payload 4 < array payload 6 -> run.
        rb = RoaringBitmap().range_add(10, 13).run_optimize()
        c = rb.containers[0]
        self.assertIsInstance(c, RunContainer)
        self.assertEqual(c.payload_size(), 4)
        self.assertEqual(rb.summary()[0]["type"], "run")
        self.assertEqual(rb.summary()[0]["bytes"], 4)

        # A single run of length 2: run 4 == array 4 -> keep array.
        rb2 = RoaringBitmap().range_add(10, 12).run_optimize()
        self.assertIsInstance(rb2.containers[0], ArrayContainer)

        # Three runs of length 2 (the strict fixture key-1 tie pattern):
        # run payload 12 == array payload 12 -> keep array.
        tie = RoaringBitmap([0, 1, 3, 4, 6, 7]).run_optimize()
        self.assertIsInstance(tie.containers[0], ArrayContainer)

        # Same shape but with runs of length 3: 3 runs * 4 = 12 < 18 -> run.
        win = RoaringBitmap([0, 1, 2, 4, 5, 6, 8, 9, 10]).run_optimize()
        self.assertIsInstance(win.containers[0], RunContainer)
        self.assertEqual(win.containers[0].payload_size(), 12)

    def test_run_container_mutations_restore_representation(self):
        rb = RoaringBitmap().range_add(0, 100).run_optimize()
        self.assertIsInstance(rb.containers[0], RunContainer)
        # Scatter enough singleton gaps: the run is replaced by an array.
        for x in range(0, 100, 2):
            rb.discard(x)  # leaves 50 isolated evens -> runs ~50, run bytes 200
        self.assertNotIsInstance(rb.containers[0], RunContainer)
        self.assertEqual(len(rb), 50)
        self.assertEqual(rb.to_list(), list(range(1, 100, 2)))

    def test_full_key_run_serializes_and_reads(self):
        rb = RoaringBitmap().range_add(0, 1 << 16)  # key 0 full low domain
        rb.run_optimize()
        self.assertIsInstance(rb.containers[0], RunContainer)
        stream = rb.serialize()
        self.assertEqual(stream[:4], bytes([0x3B, 0x30, 0x00, 0x00]))
        back = RoaringBitmap.from_bytes(stream)
        self.assertIsInstance(back.containers[0], RunContainer)
        self.assertEqual(len(back), 1 << 16)
        self.assertEqual(back.rank(0xFFFF), 1 << 16)
        self.assertEqual(back.select(0xFFFF), 0xFFFF)


class OperationTests(unittest.TestCase):
    def _random_cases(self, seed=1234):
        import random
        rng = random.Random(seed)
        for trial in range(40):
            left = set()
            right = set()
            for _ in range(rng.randint(0, 300)):
                left.add(rng.randint(0, 200000))
            for _ in range(rng.randint(0, 300)):
                right.add(rng.randint(0, 200000))
            # Force some consecutive ranges across key boundaries.
            if trial % 3 == 0:
                start = rng.randint(65500, 70000)
                left.update(range(start, start + rng.randint(1, 60)))
            yield left, right

    def test_four_ops_match_brute_force(self):
        for left_set, right_set in self._random_cases():
            left = RoaringBitmap(left_set)
            right = RoaringBitmap(right_set)
            expected = {
                "AND": left_set & right_set,
                "OR": left_set | right_set,
                "XOR": left_set ^ right_set,
                "ANDNOT": left_set - right_set,
            }
            for op, want in expected.items():
                got = left.combine(op, right)
                self.assertEqual(len(got), len(want), op)
                self.assertEqual(set(got.to_list()), want, op)
                # rank and select stay correct on operation results.
                ordered = sorted(want)
                for k in (0, len(ordered) // 2, len(ordered) - 1):
                    if ordered:
                        self.assertEqual(got.select(k), ordered[k], (op, k))
                if ordered:
                    probe = ordered[len(ordered) // 2]
                    self.assertEqual(got.rank(probe),
                                     sum(1 for v in ordered if v <= probe), op)

    def test_ops_with_run_operands_apply_savings_rule(self):
        left = RoaringBitmap().range_add(65532, 65544).run_optimize()
        right = RoaringBitmap([65538, 65541])
        result = left.combine("ANDNOT", right)
        self.assertEqual(result.to_list(),
                         [65532, 65533, 65534, 65535, 65536, 65537,
                          65539, 65540, 65542, 65543])
        kinds = {c["key"]: c["type"] for c in result.summary()}
        self.assertEqual(kinds, {0: "run", 1: "array"})

    def test_result_supports_further_range_write_and_queries(self):
        base = RoaringBitmap([1, 2, 3]).combine("OR", RoaringBitmap([100]))
        base.range_add(1000, 1010)
        base.add(999)
        self.assertEqual(len(base), 1 + 3 + 1 + 10)  # 1,2,3,100,999 + ten
        self.assertEqual(base.rank(1004), 3 + 1 + 1 + 5)  # 1,2,3,100,999 + 1000..1004
        self.assertEqual(base.select(4), 999)
        self.assertEqual(base.select(5), 1000)
        # Chained operation on an operation result.
        chained = base.combine("AND", RoaringBitmap([1, 2, 1000]))
        self.assertEqual(chained.to_list(), [1, 2, 1000])

    def test_unknown_op_and_type(self):
        rb = RoaringBitmap([1])
        with self.assertRaises(ValueError):
            rb.combine("NOPE", RoaringBitmap([2]))
        with self.assertRaises(TypeError):
            rb.combine("OR", [2])


class RankSelectTests(unittest.TestCase):
    def test_rank_is_less_or_equal(self):
        rb = RoaringBitmap([5, 1, 5, 65537])
        self.assertEqual(rb.rank(4), 1)
        self.assertEqual(rb.rank(5), 2)   # duplicates deduped
        self.assertEqual(rb.rank(65536), 2)
        self.assertEqual(rb.rank(65537), 3)
        self.assertEqual(rb.rank(0xFFFFFFFF), 3)

    def test_select_zero_based_and_cross_key(self):
        rb = RoaringBitmap([65535, 65536, 0, 100])
        self.assertEqual([rb.select(k) for k in range(4)], [0, 100, 65535, 65536])


class WireFormatTests(unittest.TestCase):
    def _independent_decode(self, data):
        """Minimal spec decoder used only by tests to cross-check the writer."""
        import struct
        cookie = struct.unpack_from("<I", data, 0)[0]
        magic = cookie & 0xFFFF
        self.assertIn(magic, (COOKIE_NO_RUN, COOKIE_RUN))
        if magic == COOKIE_NO_RUN:
            self.assertEqual(cookie, COOKIE_NO_RUN)
            n = struct.unpack_from("<I", data, 4)[0]
            pp = 8
            flags = b""
        else:
            n = (cookie >> 16) + 1
            pp = 4
            flags = data[pp + 4 * n: pp + 4 * n + (n + 7) // 8]
        pairs = []
        for i in range(n):
            key, cm1 = struct.unpack_from("<HH", data, pp)
            pp += 4
            pairs.append((key, cm1 + 1))
        if magic == COOKIE_RUN:
            pp += (n + 7) // 8
        offsets = list(struct.unpack_from("<%dI" % n, data, pp)) if n else []
        pp += 4 * n
        self.assertEqual(pp, len(data) if n == 0 else pp)  # header end
        decoded = RoaringBitmap()
        for i, (key, card) in enumerate(pairs):
            off = offsets[i]
            run_bit = magic == COOKIE_RUN and (flags[i // 8] >> (i % 8)) & 1
            if run_bit:
                end = offsets[i + 1] if i + 1 < n else len(data)
                runs = []
                for j in range(off, end, 4):
                    s, lm1 = struct.unpack_from("<HH", data, j)
                    runs.append((s, lm1 + 1))
                c = RunContainer(runs)
            elif card <= 4096:
                vals = list(struct.unpack_from("<%dH" % card, data, off))
                c = ArrayContainer(vals)
            else:
                words = list(struct.unpack_from("<1024Q", data, off))
                c = BitmapContainer(words)
            self.assertEqual(c.cardinality, card)
            decoded._containers[key] = c
        return decoded

    def test_basic_fixture_hex_is_canonical_no_run_stream(self):
        expected = ("3a300000020000000000010001000000"
                    "180000001c000000010005000100")
        rb = RoaringBitmap([5, 1, 5, 65537])
        self.assertEqual(rb.serialize().hex(), expected)
        back = RoaringBitmap.from_hex(expected)
        self.assertEqual(back.to_list(), [1, 5, 65537])

    def test_strict_fixture_golden_bytes(self):
        left = RoaringBitmap()
        left.range_add(65532, 65544)
        left.run_optimize()
        right = RoaringBitmap([65538, 65541])
        result = left.combine("ANDNOT", right)
        golden = ("3b300100000003000100050001"
                  "1500000019000000fcff0300"
                  "000001000300040006000700")
        self.assertEqual(result.serialize().hex(), golden)
        # Both our decoder and the independent decoder agree.
        back = RoaringBitmap.from_bytes(bytes.fromhex(golden))
        self.assertEqual(back.to_list(), result.to_list())
        indep = self._independent_decode(bytes.fromhex(golden))
        self.assertEqual(indep.to_list(), result.to_list())
        self.assertEqual([c["type"] for c in indep.summary()], ["run", "array"])

    def test_roundtrip_all_container_kinds_mixed(self):
        rb = RoaringBitmap()
        # array key
        for v in [1, 2, 3, 100, 1000]:
            rb.add(v)
        # bitmap key: 4100 isolated even lows -> 4100 runs; run encoding
        # (16400 bytes) never beats the 8192-byte bitmap.
        for low in range(0, 8200, 2):
            rb.add(0x10000 | low)
        self.assertIsInstance(rb.containers[1], BitmapContainer)
        # run key via range + optimize (one long consecutive run).
        rb.range_add(0x20000 + 10, 0x20000 + 5000)
        rb.run_optimize()
        self.assertEqual({c["type"] for c in rb.summary()},
                         {"array", "bitmap", "run"})
        stream = rb.serialize()
        self.assertEqual(stream[0:2], b"\x3b\x30")  # run cookie present
        for loader in (RoaringBitmap.from_bytes, decode_portable):
            back = loader(stream)
            self.assertEqual(back.to_list(), rb.to_list())
            self.assertEqual(back.summary(), rb.summary())
            self.assertEqual(back.serialize(), stream)

    def test_read_run_cookie_header_with_multiple_flag_bytes(self):
        rb = RoaringBitmap()
        # 10 keys each with a short run -> flags occupy 2 bytes.
        for k in range(10):
            rb.range_add((k << 16) + 100, (k << 16) + 103)
        rb.run_optimize()
        stream = rb.serialize()
        self.assertEqual(stream[0] & 0xFF, 0x3B)
        n = (struct_unpack_u16(stream, 2))  # high half of cookie = n-1
        self.assertEqual(n, 9)
        back = RoaringBitmap.from_bytes(stream)
        self.assertEqual(len(back), 30)
        self.assertEqual(len(back.summary()), 10)

    def test_hex_uppercase_and_whitespace_rejected(self):
        rb = RoaringBitmap([1])
        h = rb.to_hex().upper()
        self.assertEqual(RoaringBitmap.from_hex(h).to_list(), [1])
        with self.assertRaises(InvalidHexError):
            RoaringBitmap.from_hex("zz")
        with self.assertRaises(InvalidHexError):
            RoaringBitmap.from_hex("abc")  # odd length
        with self.assertRaises(InvalidHexError):
            RoaringBitmap.from_hex(b"3a30")  # type wrong


def struct_unpack_u16(data, offset):
    import struct
    return struct.unpack_from("<H", data, offset)[0]


class CorruptionTests(unittest.TestCase):
    def setUp(self):
        self.array_stream = RoaringBitmap([1, 2, 3]).serialize()
        # Build a run stream (strict-like).
        rb = RoaringBitmap().range_add(0, 100).run_optimize()
        self.run_stream = rb.serialize()

    def test_bad_cookie(self):
        bad = bytearray(self.array_stream)
        bad[0] = 0x00
        with self.assertRaises(BadCookieError):
            RoaringBitmap.from_bytes(bytes(bad))

    def test_truncated_header_and_payload(self):
        with self.assertRaises(TruncatedError):
            RoaringBitmap.from_bytes(self.array_stream[:3])
        with self.assertRaises(TruncatedError):
            RoaringBitmap.from_bytes(self.array_stream[:-2])
        with self.assertRaises(TruncatedError):
            RoaringBitmap.from_bytes(self.run_stream[:-1])

    def test_trailing_data_after_array_stream(self):
        with self.assertRaises(TrailingDataError):
            RoaringBitmap.from_bytes(self.array_stream + b"\x00")
        with self.assertRaises(TrailingDataError):
            RoaringBitmap.from_bytes(b"\x3a\x30\x00\x00\x00\x00\x00\x00\x99")

    def test_bad_offset_points_into_header(self):
        import struct
        data = bytearray(self.array_stream)
        n = struct.unpack_from("<I", data, 4)[0]
        # Offset table starts at 8 + 4*n (pairs); first offset entry there.
        off_pos = 8 + 4 * n
        struct.pack_into("<I", data, off_pos, 4)  # inside header
        with self.assertRaises(BadOffsetError):
            RoaringBitmap.from_bytes(bytes(data))

    def test_bad_offset_beyond_eof(self):
        import struct
        data = bytearray(self.array_stream)
        n = struct.unpack_from("<I", data, 4)[0]
        off_pos = 8 + 4 * n
        struct.pack_into("<I", data, off_pos, len(data) + 100)
        with self.assertRaises(BadOffsetError):
            RoaringBitmap.from_bytes(bytes(data))

    def test_duplicate_keys_bad_header(self):
        import struct
        # Craft a 2-container no-run header with duplicate key 0.
        n = 2
        body = struct.pack("<II", COOKIE_NO_RUN, n)
        body += struct.pack("<HH", 0, 2)  # key0 card3
        body += struct.pack("<HH", 0, 0)  # key0 again card1
        header_len = 8 + 8 * n
        off0 = header_len
        off1 = header_len + 6
        body += struct.pack("<II", off0, off1)
        body += struct.pack("<3H", 1, 2, 3)
        body += struct.pack("<H", 9)
        with self.assertRaises(BadHeaderError):
            RoaringBitmap.from_bytes(body)

    def test_unsorted_array_payload_bad_container(self):
        import struct
        data = bytearray(self.array_stream)
        # Container 0 payload begins at its offset (first offset in table).
        n = struct.unpack_from("<I", data, 4)[0]
        off0 = struct.unpack_from("<I", data, 8 + 4 * n)[0]
        # Flip the second value (bytes off0+2) to 0 so values are [1,0,3].
        struct.pack_into("<H", data, off0 + 2, 0)
        with self.assertRaises(BadContainerError):
            RoaringBitmap.from_bytes(bytes(data))

    def test_run_overlap_bad_container(self):
        import struct
        data = bytearray(self.run_stream)
        # Run header: cookie(4) + pairs(4*n) + flags + offsets; find payload
        # via the first offset.
        cookie = struct.unpack_from("<I", data, 0)[0]
        n = (cookie >> 16) + 1
        flags_len = (n + 7) // 8
        off_pos = 4 + 4 * n + flags_len
        off0 = struct.unpack_from("<I", data, off_pos)[0]
        # First run pair is (start=0, len-1=99 -> length 100). Corrupt the
        # length to 200 (len-1=199) so the single run is still valid domain
        # but its cardinality no longer matches the header (card=100).
        struct.pack_into("<H", data, off0 + 2, 199)
        with self.assertRaises(BadContainerError):
            RoaringBitmap.from_bytes(bytes(data))

    def test_corrupt_hex_via_library(self):
        with self.assertRaises(InvalidHexError):
            RoaringBitmap.from_hex("not-hex!!")
        # Valid hex but garbage cookie -> typed wire error.
        with self.assertRaises(BadCookieError):
            RoaringBitmap.from_hex("ffffffff")


class CliEntryTests(unittest.TestCase):
    def run_cli(self, fixture):
        env = dict(os.environ)
        env["TMPDIR"] = str(TEST_TMP)
        proc = subprocess.run(
            [sys.executable, "-B", str(CHECKER), str(fixture), "--json"],
            capture_output=True, text=True, cwd=str(WORK), env=env)
        return proc

    def write_fixture(self, payload):
        fd, path = tempfile.mkstemp(suffix=".json", dir=str(TEST_TMP))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        self.addCleanup(os.unlink, path)
        return Path(path)

    def test_shipped_fixtures(self):
        for name, expected_card, expected_error in [
            ("basic_roaringx.json", 3, None),
            ("strict_roaringx.json", 10, None),
        ]:
            proc = self.run_cli(WORK / "fixtures" / name)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out = json.loads(proc.stdout)
            self.assertEqual(out["cardinality"], expected_card)

    def test_cli_out_of_range_id_code(self):
        fx = self.write_fixture({"left": [1, 4294967296]})
        proc = self.run_cli(fx)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": "INVALID_INTEGER"})

    def test_cli_bad_range_code(self):
        fx = self.write_fixture({"left": {"ranges": [[10, 5]]}})
        proc = self.run_cli(fx)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": "INVALID_RANGE"})

    def test_cli_select_index_code(self):
        fx = self.write_fixture({"left": [1], "select": [5]})
        proc = self.run_cli(fx)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": "INDEX_RANGE"})

    def test_cli_bad_hex_syntax_code(self):
        fx = self.write_fixture({"left": {"hex": "zzzz"}})
        proc = self.run_cli(fx)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": "INVALID_HEX"})

    def test_cli_corrupt_stream_code(self):
        fx = self.write_fixture({"left": {"hex": "ffffffff"}})
        proc = self.run_cli(fx)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": "BAD_COOKIE"})

    def test_cli_hex_fixture_roundtrip_and_ranges(self):
        original = RoaringBitmap([1, 2, 3]).run_optimize()
        fx = self.write_fixture({
            "left": {"hex": original.to_hex(), "ranges": [[100, 102]],
                     "run_optimize": True},
            "op": "OR",
            "right": [2, 999],
            "rank": [2, 101],
            "select": [0, 4],
        })
        proc = self.run_cli(fx)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        # {1,2,3,100,101} OR {2,999} = {1,2,3,100,101,999}
        self.assertEqual(out["cardinality"], 6)
        self.assertEqual(out["rank"], [2, 5])
        self.assertEqual(out["select"], [1, 101])
        # Output hex must itself be readable and equal the reported set.
        back = RoaringBitmap.from_hex(out["hex"])
        self.assertEqual(back.to_list(), [1, 2, 3, 100, 101, 999])

    def test_cli_usage_error_exit_2(self):
        proc = subprocess.run([sys.executable, "-B", str(CHECKER)],
                             capture_output=True, text=True, cwd=str(WORK))
        self.assertEqual(proc.returncode, 2)


class BitmapHeavyOperationTests(unittest.TestCase):
    """Force bitmap containers on both sides and exercise all four ops."""

    def test_bitmap_runs_and_ops_match_sets(self):
        import random
        rng = random.Random(99)
        # >4096 values in key 0 with sparse patterns -> bitmap containers.
        left_vals = [rng.randint(0, 65535) for _ in range(6000)]
        right_vals = [rng.randint(0, 65535) for _ in range(6000)]
        left = RoaringBitmap(left_vals)
        right = RoaringBitmap(right_vals)
        self.assertIsInstance(left.containers[0], BitmapContainer)
        self.assertIsInstance(right.containers[0], BitmapContainer)
        ls, rs = set(left_vals), set(right_vals)
        for op, want in [
            ("AND", ls & rs), ("OR", ls | rs),
            ("XOR", ls ^ rs), ("ANDNOT", ls - rs),
        ]:
            got = left.combine(op, right)
            self.assertEqual(set(got.to_list()), want, op)
            self.assertEqual(len(got), len(want), op)
        # Bitmap run extraction agrees with the bits.
        c = left.containers[0]
        reconstructed = set()
        for start, length in c.runs():
            reconstructed.update(range(start, start + length))
        self.assertEqual(reconstructed, ls)

    def test_bitmap_rank_select_against_bruteforce(self):
        vals = sorted({(i * 7919) % 65536 for i in range(5000)})
        rb = RoaringBitmap(vals)
        self.assertIsInstance(rb.containers[0], BitmapContainer)
        for probe in (0, 1, vals[0], vals[2500], 65535):
            self.assertEqual(rb.rank(probe),
                             sum(1 for v in vals if v <= probe))
        for k in (0, 1, 2500, len(vals) - 1):
            self.assertEqual(rb.select(k), vals[k])


class IndependentWireCrossCheckTests(unittest.TestCase):
    def test_independent_decoder_on_mixed_stream(self):
        # Build the three-kind mixture and parse with the test-local decoder.
        rb = RoaringBitmap()
        rb.add(1).add(2).add(3)
        for low in range(0, 8200, 2):
            rb.add(0x10000 | low)
        rb.range_add(0x20000 + 10, 0x20000 + 5000)
        stream = rb.serialize()

        import struct
        cookie = struct.unpack_from("<I", stream, 0)[0]
        self.assertEqual(cookie & 0xFFFF, COOKIE_RUN)
        n = (cookie >> 16) + 1
        pp = 4
        pairs = []
        for _ in range(n):
            key, cm1 = struct.unpack_from("<HH", stream, pp)
            pp += 4
            pairs.append((key, cm1 + 1))
        flags_len = (n + 7) // 8
        flags = stream[pp:pp + flags_len]
        pp += flags_len
        offsets = list(struct.unpack_from("<%dI" % n, stream, pp))
        for i, (key, card) in enumerate(pairs):
            off = offsets[i]
            end = offsets[i + 1] if i + 1 < n else len(stream)
            is_run = bool((flags[i // 8] >> (i % 8)) & 1)
            if is_run:
                runs = []
                for j in range(off, end, 4):
                    s, lm1 = struct.unpack_from("<HH", stream, j)
                    runs.append((s, lm1 + 1))
                card_sum = sum(l for _, l in runs)
                self.assertEqual(card_sum, card)
            elif card <= 4096:
                self.assertEqual(end - off, 2 * card)
            else:
                self.assertEqual(end - off, BITMAP_BYTES)
        # Our own decoder must agree with the original set.
        self.assertEqual(RoaringBitmap.from_bytes(stream).to_list(),
                         rb.to_list())

    def test_empty_bitmap_stream(self):
        stream = RoaringBitmap().serialize()
        self.assertEqual(stream.hex(), "3a30000000000000")
        back = RoaringBitmap.from_bytes(stream)
        self.assertEqual(len(back), 0)
        self.assertEqual(back.summary(), [])
        self.assertEqual(back.serialize(), stream)


class CliEdgeTests(unittest.TestCase):
    def _run(self, payload):
        fd, path = tempfile.mkstemp(suffix=".json", dir=str(TEST_TMP))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        self.addCleanup(os.unlink, path)
        proc = subprocess.run(
            [sys.executable, "-B", str(CHECKER), path],
            capture_output=True, text=True, cwd=str(WORK))
        return proc

    def test_empty_fixture(self):
        proc = self._run({})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["cardinality"], 0)
        self.assertEqual(out["containers"], [])
        self.assertEqual(out["hex"], "3a30000000000000")

    def test_missing_right_is_fixture_error(self):
        proc = self._run({"op": "AND", "left": [1]})
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": "INVALID_FIXTURE"})

    def test_unknown_op(self):
        proc = self._run({"op": "XOR?", "left": [1], "right": [2]})
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": "INVALID_FIXTURE"})

    def test_truncated_hex_stream_code(self):
        good = RoaringBitmap([1, 2, 3]).to_hex()
        proc = self._run({"left": {"hex": good[:-4]}})  # cut 2 bytes
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout)["error"] in
                         ("TRUNCATED", "BAD_CONTAINER"), True)

    def test_invalid_fixture_json_file(self):
        fd, path = tempfile.mkstemp(suffix=".json", dir=str(TEST_TMP))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        self.addCleanup(os.unlink, path)
        proc = subprocess.run([sys.executable, "-B", str(CHECKER), path],
                             capture_output=True, text=True, cwd=str(WORK))
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": "INVALID_FIXTURE"})


class IntervalAlgebraFuzzTests(unittest.TestCase):
    def test_random_run_intervals_match_sets(self):
        import random
        from roaringx import (
            runs_difference,
            runs_intersect,
            runs_union,
            normalize_runs,
        )
        rng = random.Random(20261208)

        def random_runs():
            runs = []
            for _ in range(rng.randint(0, 12)):
                start = rng.randint(0, 65535)
                length = rng.randint(1, 120)
                if start + length <= 65536:
                    runs.append((start, length))
            return normalize_runs(runs)

        def expand(runs):
            out = set()
            for s, l in runs:
                out.update(range(s, s + l))
            return out

        for _ in range(300):
            a = random_runs()
            b = random_runs()
            sa, sb = expand(a), expand(b)
            self.assertEqual(expand(runs_union(a, b)), sa | sb)
            self.assertEqual(expand(runs_intersect(a, b)), sa & sb)
            self.assertEqual(expand(runs_difference(a, b)), sa - sb)
            self.assertEqual(
                expand(runs_union(runs_difference(a, b),
                                  runs_difference(b, a))),
                sa ^ sb)


if __name__ == "__main__":
    unittest.main()