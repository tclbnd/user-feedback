import json
import os
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

BIN = Path("./msgpackx").resolve()
BIN_ASAN = Path("./msgpackx_asan").resolve()

FNV_OFFSET = 0xcbf29ce484222325
FNV_PRIME = 0x100000001b3
MASK64 = (1 << 64) - 1


def fnv1a(data, h=FNV_OFFSET):
    for b in data:
        h ^= b
        h = (h * FNV_PRIME) & MASK64
    return h


def _emit_literals(out, lits):
    j = 0
    while j < len(lits):
        chunk = lits[j:j + 128]
        out.append(len(chunk) - 1)
        out.extend(chunk)
        j += 128


def lz77_encode(data):
    """与 C 端同规范的贪心 LZ77 编码器，仅用于构造测试输入。"""
    out = bytearray()
    i = 0
    n = len(data)
    lits = bytearray()
    head = [-1] * 32768   # -1 = 空槽，位置下标可含 0

    while i < n:
        best = 0
        best_at = -1
        start = max(0, i - 32768)
        if i + 4 <= n:
            h = ((data[i] << 24) | (data[i + 1] << 16) |
                 (data[i + 2] << 8) | data[i + 3]) % 32768
            cp = head[h]
            if cp >= 0 and cp >= start and i - cp <= 32768:
                mx = min(130, n - i)   # 匹配不得超出输入末尾
                k = 0
                while k < mx and data[cp + k] == data[i + k]:
                    k += 1
                if k >= 4:
                    best, best_at = k, cp
            head[h] = i
        if best >= 4:
            _emit_literals(out, lits)
            lits = bytearray()
            dist = i - best_at
            out.append(0x80 | (best - 3))
            out.extend(struct.pack(">H", dist))
            i += best
        else:
            lits.append(data[i])
            i += 1
    _emit_literals(out, lits)
    return bytes(out)


def rec(codec, raw, comp=None):
    if comp is None:
        comp = raw if codec == 0 else lz77_encode(raw)
    crc = zlib.crc32(raw) & 0xFFFFFFFF
    return struct.pack("<BBIII", codec, 0, len(raw), len(comp), crc) + comp


def archive(records, rcnt=None, flags=0):
    if rcnt is None:
        rcnt = len(records)
    out = bytearray(b"MPKA01\x00\x00" + struct.pack("<II", rcnt, flags))
    for r in records:
        out += r
    return bytes(out)


def raw_rec(payload, codec=0, comp=None):
    return rec(codec, payload, comp)


class AdvTest(unittest.TestCase):
    def run_decoder(self, blob, asan=False):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.mpk"
            p.write_bytes(blob)
            r = subprocess.run(
                [str(BIN_ASAN if asan else BIN), "decode", str(p)],
                capture_output=True, text=True)
            return r

    def expect_error(self, blob, code, asan=False):
        r = self.run_decoder(blob, asan)
        self.assertEqual(r.returncode, 1, (r.stdout, r.stderr))
        d = json.loads(r.stdout)
        self.assertFalse(d["ok"])
        self.assertEqual(d["error"], code, r.stdout)
        if asan:
            self.assertEqual(r.stderr, "", r.stderr)

    def expect_ok(self, blob, asan=False):
        r = self.run_decoder(blob, asan)
        self.assertEqual(r.returncode, 0, (r.stdout, r.stderr))
        if asan:
            self.assertEqual(r.stderr, "", r.stderr)
        return json.loads(r.stdout)

    # ---------- 外层容器 ----------
    def test_truncated_header(self):
        self.expect_error(b"MPKA01\x00\x00" + b"\x00" * 4, "TRUNCATED")
        self.expect_error(b"", "TRUNCATED")

    def test_bad_magic(self):
        self.expect_error(b"NOPE0000" + b"\x00" * 16, "BAD_MAGIC")

    def test_bad_header(self):
        self.expect_error(archive([], rcnt=0), "BAD_HEADER")
        self.expect_error(archive([raw_rec(b"\x01")], flags=7), "BAD_HEADER")

    def test_truncated_record(self):
        blob = archive([raw_rec(b"\x01")])
        self.expect_error(blob[:-1], "TRUNCATED")          # 缺负载
        self.expect_error(blob[:16 + 10], "TRUNCATED")     # 缺记录头

    def test_trailing_data(self):
        self.expect_error(archive([raw_rec(b"\x01")]) + b"\x00", "TRAILING_DATA")

    def test_bad_codec(self):
        r = struct.pack("<BBIII", 9, 0, 1, 1, 0) + b"\x01"
        self.expect_error(archive([r]), "BAD_CODEC")

    def test_reserved_nonzero(self):
        good = b"\x01"
        r = struct.pack("<BBIII", 0, 1, 1, 1, zlib.crc32(good)) + good
        self.expect_error(archive([r]), "BAD_HEADER")

    def test_raw_len_zero(self):
        r = struct.pack("<BBIII", 0, 0, 0, 1, 0) + b"\x00"
        self.expect_error(archive([r]), "BAD_MSGPACK")

    def test_bomb_per_record_raw(self):
        r = struct.pack("<BBIII", 0, 0, 4 * 1024 * 1024 + 1, 1, 0) + b"\x00"
        self.expect_error(archive([r]), "BOMB_LIMIT")

    def test_bomb_per_record_comp(self):
        r = struct.pack("<BBIII", 1, 0, 1024, 8 * 1024 * 1024 + 1, 0) + b"\x00"
        self.expect_error(archive([r]), "BOMB_LIMIT")

    def test_bomb_total(self):
        big = b"\xC6" + struct.pack(">I", 4 * 1024 * 1024 - 5) + b"\x00" * (4 * 1024 * 1024 - 5)
        one = rec(1, big)  # 16 条各 4 MiB（累计正好 64 MiB，合法）
        records = [one] * 16
        # 第 17 条仅 1B 解压数据，使累计突破 64 MiB；头/负载自洽以隔离 BOMB_LIMIT
        records.append(raw_rec(b"\x01"))
        self.expect_error(archive(records), "BOMB_LIMIT")

    def test_comp_zero_and_codec0_mismatch(self):
        r = struct.pack("<BBIII", 1, 0, 10, 0, 0)
        self.expect_error(archive([r]), "BAD_BITSTREAM")
        r2 = struct.pack("<BBIII", 0, 0, 10, 9, 0) + b"\x00" * 9
        self.expect_error(archive([r2]), "BAD_BITSTREAM")

    def test_bad_crc(self):
        r = struct.pack("<BBIII", 0, 0, 1, 1, 0xDEADBEEF) + b"\x01"
        self.expect_error(archive([r]), "BAD_CRC")

    # ---------- LZ77 内层流 ----------
    def test_lz_valid_overlap(self):
        body = b"ABC" + b"ABC" * 4 + b"AB"   # 17B 解压负载
        target = b"\xC4\x11" + body          # bin8(len=17) 合法 MessagePack，共 19B
        stream = bytearray()
        stream.append(4)                     # 5 字面量：C4 11 + ABC
        stream.extend(b"\xC4\x11ABC")
        # 回溯 12B（dist=3，重叠拷贝）产出 ABCABCABCABC
        stream.append(0x80 | (12 - 3))
        stream.extend(struct.pack(">H", 3))
        stream.append(1)                     # 2 字面量 AB
        stream.extend(b"AB")
        r = rec(1, target, bytes(stream))
        d = self.expect_ok(archive([r]))
        self.assertEqual(d["raw_bytes"], len(target))

    def test_lz_zero_distance(self):
        stream = bytes([0x80, 0x00, 0x00])
        self.expect_error(archive([rec(1, b"\x01", stream)]), "BAD_BITSTREAM")

    def test_lz_distance_too_big(self):
        stream = bytes([0x00, 0x41, 0x80, 0x80, 0x00])  # lit A, dist=32768
        self.expect_error(archive([rec(1, b"AA", stream)]), "BAD_BITSTREAM")

    def test_lz_distance_beyond_output(self):
        stream = bytes([0x00, 0x41, 0x80, 0x00, 0x05])  # dist=5 > op=1
        self.expect_error(archive([rec(1, b"AA", stream)]), "BAD_BITSTREAM")

    def test_lz_literal_underrun(self):
        stream = bytes([0x03, 0x41, 0x42])  # 要 4 字面量只给 2
        self.expect_error(archive([rec(1, b"ABCD", stream)]), "BAD_BITSTREAM")

    def test_lz_output_overflow_and_residual(self):
        # raw_len 声明 2，字面量令牌却产出 3B（CRC 按 raw_len 预填以隔离位流错误）
        payload = bytes([0x02, 0x41, 0x42, 0x43])
        r = struct.pack("<BBIII", 1, 0, 2, len(payload),
                        zlib.crc32(b"\x00" * 2)) + payload
        self.expect_error(archive([r]), "BAD_BITSTREAM")
        # 输出不足且输入耗尽
        payload2 = bytes([0x00, 0x41])
        r2 = struct.pack("<BBIII", 1, 0, 3, len(payload2),
                         zlib.crc32(b"\x00" * 3)) + payload2
        self.expect_error(archive([r2]), "BAD_BITSTREAM")

    def test_lz_roundtrip_fuzz_small(self):
        import random
        rng = random.Random(42)
        for _ in range(40):
            n = rng.randint(1, 400)
            data = bytes(rng.randrange(4) for _ in range(n))  # 小字母表高重复
            if len(data) < 256:
                target = b"\xC4" + bytes([len(data)]) + data
            else:
                target = b"\xC5" + struct.pack(">H", len(data)) + data
            stream = lz77_encode(target)   # 压缩整条 MessagePack 字节
            d = self.expect_ok(archive([rec(1, target, comp=stream)]))
            self.assertEqual(d["raw_bytes"], len(target))

    # ---------- MessagePack 整数最短编码 ----------
    def test_uint_canonical(self):
        for bad in [b"\xCC\x00", b"\xCC\x7F", b"\xCD\x00\x01", b"\xCD\x00\xFF",
                    b"\xCE\x00\x00\x00\x01", b"\xCE\x00\x00\xFF\xFF",
                    b"\xCF\x00\x00\x00\x00\xFF\xFF\xFF\xFF"]:
            self.expect_error(archive([raw_rec(bad)]), "NON_CANONICAL")
        for good in [b"\xCC\x80", b"\xCD\x01\x00", b"\xCE\x00\x01\x00\x00",
                     b"\xCF\x00\x00\x00\x01\x00\x00\x00\x00", b"\x7F", b"\xE0"]:
            self.expect_ok(archive([raw_rec(good)]))

    def test_int_canonical(self):
        # 非法：各宽度可被更短 fixint/更窄宽度表示的边界值
        for bad in [b"\xD0\xE0", b"\xD0\xFF", b"\xD1\xFF\x80", b"\xD1\xFF\xFF",
                    b"\xD2\xFF\xFF\x80\x00", b"\xD2\xFF\xFF\xFF\xFF",
                    b"\xD3\xFF\xFF\xFF\xFF\x80\x00\x00\x00",
                    b"\xD3\x00\x00\x00\x00\x00\x00\x00\x01"]:
            self.expect_error(archive([raw_rec(bad)]), "NON_CANONICAL")
        # 合法：各宽度允许区间端点
        for good in [b"\xD0\xDF", b"\xD0\x80", b"\xD1\xFF\x7F", b"\xD1\x80\x00",
                     b"\xD2\xFF\xFF\x7F\xFF", b"\xD2\x80\x00\x00\x00",
                     b"\xD3\x80\x00\x00\x00\x00\x00\x00\x00",
                     b"\xD3\xFF\xFF\xFF\xFF\x7F\xFF\xFF\xFF"]:
            self.expect_ok(archive([raw_rec(good)]))

    # ---------- 浮点 ----------
    def test_float_special(self):
        for bits in ["7FC00000", "7F800000", "FF800000", "80000000"]:
            self.expect_error(archive([raw_rec(b"\xCA" + bytes.fromhex(bits))]),
                              "NON_CANONICAL")
        for bits in ["7FF8000000000000", "7FF0000000000000", "FFF0000000000000",
                     "8000000000000000"]:
            self.expect_error(archive([raw_rec(b"\xCB" + bytes.fromhex(bits))]),
                              "NON_CANONICAL")
        self.expect_ok(archive([raw_rec(b"\xCA\x3F\x80\x00\x00")]))   # 1.0
        self.expect_ok(archive([raw_rec(b"\xCB\x3F\xF0\x00\x00\x00\x00\x00\x00")]))
        self.expect_ok(archive([raw_rec(b"\xCA\x00\x00\x00\x00")]))   # +0.0

    # ---------- 字符串 / 二进制前缀与 UTF-8 ----------
    def test_str_bin_prefix(self):
        self.expect_error(archive([raw_rec(b"\xD9\x1F" + b"a" * 31)]), "NON_CANONICAL")
        self.expect_ok(archive([raw_rec(b"\xD9\x20" + b"a" * 32)]))
        self.expect_error(archive([raw_rec(b"\xDA\x00\xFF" + b"a" * 255)]),
                          "NON_CANONICAL")
        self.expect_error(archive([raw_rec(b"\xDB\x00\x00\xFF\xFF" + b"a" * 65535)]),
                          "NON_CANONICAL")
        self.expect_error(archive([raw_rec(b"\xC5\x00\x0A" + b"\x00" * 10)]),
                          "NON_CANONICAL")
        self.expect_error(archive([raw_rec(b"\xC6\x00\x00\x00\x0A" + b"\x00" * 10)]),
                          "NON_CANONICAL")
        self.expect_ok(archive([raw_rec(b"\xC4\x00")]))
        self.expect_ok(archive([raw_rec(b"\xC5\x01\x00" + b"\x00" * 256)]))

    def test_bad_utf8(self):
        for bad in [b"\xA2\xC0\x80", b"\xA2\xFF\x80", b"\xA2\xE0\x80\x80",
                    b"\xA3\xED\xA0\x80", b"\xA4\xF4\x90\x80\x80", b"\xA1\x80",
                    b"\xA2\xC2\x00"]:
            self.expect_error(archive([raw_rec(bad)]), "BAD_MSGPACK")
        self.expect_ok(archive([raw_rec(b"\xA3\xE2\x82\xAC")]))  # U+20AC，3 字节

    # ---------- 禁用类型 / 截断 / 尾随 ----------
    def test_disabled_and_truncation(self):
        for t in [0xC1, 0xC7, 0xC8, 0xC9, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8]:
            self.expect_error(archive([raw_rec(bytes([t]))]), "BAD_MSGPACK")
        self.expect_error(archive([raw_rec(b"\xCC")]), "BAD_MSGPACK")
        self.expect_error(archive([raw_rec(b"\x92\x01")]), "BAD_MSGPACK")
        self.expect_error(archive([raw_rec(b"\x01\x02")]), "BAD_MSGPACK")  # 尾随
        self.expect_error(archive([raw_rec(b"\x81\xA1k")]), "BAD_MSGPACK")

    # ---------- 数组 / 映射前缀与深度 ----------
    def test_array_map_prefix(self):
        self.expect_error(archive([raw_rec(b"\xDC\x00\x01\x01")]), "NON_CANONICAL")
        self.expect_error(archive([raw_rec(b"\xDD\x00\x00\x00\x01\x01")]),
                          "NON_CANONICAL")
        self.expect_error(archive([raw_rec(b"\xDE\x00\x01\xA1a\x01")]),
                          "NON_CANONICAL")
        self.expect_error(archive([raw_rec(b"\xDF\x00\x00\x00\x01\xA1a\x01")]),
                          "NON_CANONICAL")
        self.expect_ok(archive([raw_rec(b"\xDC\x00\x10" + b"\x01" * 16)]))

    def test_depth_limit(self):
        self.expect_ok(archive([raw_rec(b"\x91" * 31 + b"\x01")]))
        self.expect_error(archive([raw_rec(b"\x91" * 32 + b"\x01")]), "DEPTH_LIMIT")
        # 深层映射：30 层映射 + 底层空映射（深度 31）合法，深度 32 即超限
        nested30 = b"\x80"
        for _ in range(30):
            nested30 = b"\x81\xA1k" + nested30
        self.expect_ok(archive([raw_rec(nested30)]))
        nested31 = b"\x80"
        for _ in range(31):
            nested31 = b"\x81\xA1k" + nested31
        self.expect_error(archive([raw_rec(nested31)]), "DEPTH_LIMIT")

    # ---------- 映射键规则 ----------
    def test_map_keys(self):
        self.expect_ok(archive([raw_rec(b"\x82\xA1a\x01\xA1b\x02")]))
        self.expect_error(archive([raw_rec(b"\x82\xA1b\x01\xA1a\x02")]),
                          "NON_CANONICAL")
        self.expect_error(archive([raw_rec(b"\x82\xA1a\x01\xA1a\x02")]),
                          "DUPLICATE_KEY")
        self.expect_error(archive([raw_rec(b"\x82\xA2ab\x01\xA1a\x02")]),
                          "NON_CANONICAL")   # 短键必须在前
        self.expect_ok(archive([raw_rec(b"\x82\xA1a\x01\xA2ab\x02")]))
        self.expect_error(archive([raw_rec(b"\x81\x01\x02")]), "BAD_MAP_KEY")
        self.expect_error(archive([raw_rec(b"\x81\xC0\x02")]), "BAD_MAP_KEY")
        # 无符号字节序：两个合法 2 字节 UTF-8 键，仅末字节 0x80 < 0xBF
        self.expect_ok(archive([raw_rec(b"\x82\xA2\xC2\x80\x01\xA2\xC2\xBF\x02")]))
        self.expect_error(archive([raw_rec(b"\x82\xA2\xC2\xBF\x01\xA2\xC2\x80\x02")]),
                          "NON_CANONICAL")

    def test_node_count_and_digest(self):
        payload = b"\x82\xA1a\x01\xA1b\x92\xC3\xA2hi"
        self.assertEqual(len(payload), 11)
        blob = archive([raw_rec(payload), raw_rec(b"\x90")])
        # 节点：map(1) + 键 a/键 b(2) + 1/[](1+1) + true/hi(2) + 空数组(1) = 8
        d = self.expect_ok(blob)
        self.assertEqual((d["records"], d["values"], d["raw_bytes"]),
                         (2, 8, len(payload) + 1))
        self.assertEqual(d["digest"], "%016x" % fnv1a(payload + b"\x90"))
    # ---------- ASan 构建下重放全部错误场景 ----------
    def test_replay_under_asan(self):
        cases = [
            (b"", "TRUNCATED"),
            (b"NOPE0000" + b"\x00" * 16, "BAD_MAGIC"),
            (archive([], rcnt=0), "BAD_HEADER"),
            (archive([raw_rec(b"\x01")]) + b"\x00", "TRAILING_DATA"),
            (archive([rec(1, b"\x01", bytes([0x80, 0, 0]))]), "BAD_BITSTREAM"),
            (archive([raw_rec(b"\xCC\x00")]), "NON_CANONICAL"),
            (archive([raw_rec(b"\xCA\x7F\xC0\x00\x00")]), "NON_CANONICAL"),
            (archive([raw_rec(b"\x81\x01\x02")]), "BAD_MAP_KEY"),
            (archive([raw_rec(b"\x82\xA1a\x01\xA1a\x02")]), "DUPLICATE_KEY"),
            (archive([raw_rec(b"\x91" * 32 + b"\x01")]), "DEPTH_LIMIT"),
        ]
        for blob, code in cases:
            self.expect_error(blob, code, asan=True)
        self.expect_ok(archive([raw_rec(b"\x81\xA1k\x2a")]), asan=True)

    # ---------- 随机模糊：任何输入都不得崩溃 ----------
    def test_fuzz_garbage(self):
        import random
        rng = random.Random(1234)
        valid = archive([raw_rec(b"\x82\xA1a\x01\xA1b\x92\xC3\xA2hi"),
                         rec(1, b"\xC4\x0A" + b"0123456789")])
        for i in range(1500):
            mode = rng.randrange(3)
            if mode == 0:
                blob = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 2000)))
            elif mode == 1:
                blob = valid[:rng.randrange(0, len(valid))]
            else:
                b = bytearray(valid)
                for _ in range(rng.randrange(1, 5)):
                    if b:
                        b[rng.randrange(len(b))] = rng.randrange(256)
                blob = bytes(b)
            for asan in (False, True):
                r = self.run_decoder(blob, asan)
                self.assertIn(r.returncode, (0, 1))
                d = json.loads(r.stdout)
                self.assertIn("ok", d)
                if asan:
                    self.assertEqual(r.stderr, "", (r.stderr, blob[:32].hex()))


if __name__ == "__main__":
    unittest.main()
