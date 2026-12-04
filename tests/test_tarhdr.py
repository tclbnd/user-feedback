import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tarhdr import inspect_archive, run_scenario  # noqa: E402
from tarhdr.parser import (  # noqa: E402
    ABSOLUTE_PATH,
    BAD_CHECKSUM,
    DUPLICATE_PATH,
    INVALID_HEX,
    INVALID_NUMBER,
    INVALID_PAX,
    LINK_ESCAPE,
    MISSING_EOF_BLOCKS,
    PATH_TRAVERSAL,
    TRUNCATED_ARCHIVE,
    UNALIGNED_ARCHIVE,
)

BLOCK = 512
ZERO = b"\x00" * BLOCK


def _octal_field(value, width):
    """按 USTAR 规则编码八进制数值字段（前导零 + NUL 填充）。"""
    text = ("%0" + str(width - 1) + "o") % value
    return text.encode("ascii") + b"\x00"


def _field(value, width):
    """编码头部字符串字段（NUL 填充到定长）。"""
    raw = value.encode("utf-8") if isinstance(value, str) else value
    return raw + b"\x00" * (width - len(raw))


def tar_header(name, *, size=0, mode=0o644, uid=0, gid=0, typeflag=b"0",
               linkname="", prefix="", magic=b"ustar\x0000",
               signed_checksum=False, corrupt_checksum=False,
               base256_size=None, base256_uid=None, base256_gid=None):
    """构造一个 512 字节 USTAR 头部，自动计算正确的校验和。"""
    blk = bytearray(BLOCK)
    blk[0:100] = _field(name, 100)
    blk[100:108] = _octal_field(mode, 8)
    blk[108:116] = _octal_field(uid, 8)
    blk[116:124] = _octal_field(gid, 8)
    if base256_size is None:
        blk[124:136] = _octal_field(size, 12)
    else:
        blk[124:136] = b"\x80" + base256_size.to_bytes(11, "big")
    if base256_uid is not None:
        blk[108:116] = b"\x80" + base256_uid.to_bytes(7, "big")
    if base256_gid is not None:
        blk[116:124] = b"\x80" + base256_gid.to_bytes(7, "big")
    blk[136:148] = _octal_field(0, 12)  # mtime
    blk[148:156] = b" " * 8             # 校验和占位
    blk[156:157] = typeflag
    blk[157:257] = _field(linkname, 100)
    blk[257:265] = magic
    blk[345:500] = _field(prefix, 155)
    if corrupt_checksum:
        blk[148:156] = _octal_field(0o777777, 8)
        return bytes(blk)
    if signed_checksum:
        chk = sum(b if b < 128 else b - 256 for b in blk)
    else:
        chk = sum(blk)
    blk[148:156] = _octal_field(chk, 8)
    return bytes(blk)


def tar_entry(name, data=b"", **kwargs):
    """构造头部 + 数据块（自动按 512 对齐填充）。"""
    hdr = tar_header(name, size=len(data), **kwargs)
    pad = (-len(data)) % BLOCK
    return hdr + data + b"\x00" * pad


def pax_header(records, typeflag=b"x", name="pax"):
    """构造 PAX 扩展头及其长度前缀记录数据。records 为 (key, value) 列表。"""
    payload = b""
    for key, value in records:
        body = key.encode() + b"=" + value.encode() + b"\n"
        prefix = b"1 "
        # 长度 = 十进制长度数字本身 + 空格 + body
        length = len(prefix) + len(body)
        prefix = str(length).encode() + b" "
        # 长度数字位数变化时修正一次
        if len(prefix) + len(body) != length:
            length = len(prefix) + len(body)
            prefix = str(length).encode() + b" "
        payload += prefix + body
    return tar_entry(name, payload, typeflag=typeflag)


def make_archive(*chunks, eof=2):
    """拼接条目并追加指定数量的全零 EOF 块。"""
    return b"".join(chunks) + ZERO * eof


class TestChecksumAndNumbers(unittest.TestCase):
    def test_valid_checksum_basic(self):
        arc = make_archive(tar_entry("a.txt", b"hi"))
        r = inspect_archive(arc.hex())
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["entries"][0]["size"], 2)

    def test_bad_checksum_is_fatal(self):
        hdr = tar_header("corrupt.txt", corrupt_checksum=True)
        r = inspect_archive((hdr + ZERO * 2).hex())
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], BAD_CHECKSUM)
        self.assertEqual(r["entries"], [])

    def test_signed_checksum_rejected_by_default_accepted_when_allowed(self):
        # 头部 name 字段置入 >=128 的字节，使有符号/无符号校验和产生差异
        hdr = tar_header("signed.txt", signed_checksum=True)
        hdr = bytearray(hdr)
        hdr[0] = 0xC3
        hdr[1] = 0xA9  # UTF-8 编码的 é
        signed = (
            sum(b if b < 128 else b - 256 for b in hdr[:148])
            + 8 * 32
            + sum(b if b < 128 else b - 256 for b in hdr[156:])
        )
        hdr[148:156] = _octal_field(signed, 8)
        hdr = bytes(hdr)
        unsigned = sum(hdr[:148]) + 8 * 32 + sum(hdr[156:])
        self.assertNotEqual(unsigned, signed)
        arc = hdr + ZERO * 2
        r_default = inspect_archive(arc.hex())
        self.assertEqual(r_default["error_code"], BAD_CHECKSUM)
        r_allowed = inspect_archive(arc.hex(), allow_signed_checksum=True)
        self.assertTrue(r_allowed["ok"], r_allowed)

    def test_invalid_octal_number(self):
        hdr = bytearray(tar_header("bad.txt"))
        hdr[124:136] = b"0000000000XY"  # 非八进制字符
        # 重算校验和使其通过校验阶段，从而暴露数值错误
        hdr[148:156] = b" " * 8
        chk = sum(hdr)
        hdr[148:156] = _octal_field(chk, 8)
        r = inspect_archive((bytes(hdr) + ZERO * 2).hex())
        self.assertEqual(r["error_code"], INVALID_NUMBER)

    def test_gnu_base256_size_uid_gid(self):
        # base-256 编码的 uid/gid（数值超过八进制字段常规范围）
        hdr = tar_header("meta.bin", base256_size=0, base256_uid=70000,
                         base256_gid=70001)
        r = inspect_archive((hdr + ZERO * 2).hex())
        self.assertTrue(r["ok"], r)
        e = r["entries"][0]
        self.assertEqual(e["uid"], 70000)
        self.assertEqual(e["gid"], 70001)

        # base-256 编码的大尺寸，需附带其声明的数据块
        big = BLOCK * 3 + 7
        hdr2 = tar_header("huge.bin", base256_size=big)
        data2 = b"\x00" * ((big + BLOCK - 1) // BLOCK * BLOCK)
        r2 = inspect_archive((hdr2 + data2 + ZERO * 2).hex())
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(r2["entries"][0]["size"], big)

    def test_negative_base256_is_invalid_number(self):
        hdr = bytearray(tar_header("neg.bin"))
        hdr[124:136] = b"\xff" + b"\xff" * 11
        hdr[148:156] = b" " * 8
        chk = sum(hdr)
        hdr[148:156] = _octal_field(chk, 8)
        r = inspect_archive((bytes(hdr) + ZERO * 2).hex())
        self.assertEqual(r["error_code"], INVALID_NUMBER)


class TestUstarPrefixAndTypes(unittest.TestCase):
    def test_prefix_name_concatenation(self):
        arc = make_archive(tar_entry("file.bin", b"ok", prefix="pkg/sub"))
        r = inspect_archive(arc.hex())
        self.assertEqual(r["entries"][0]["path"], "pkg/sub/file.bin")

    def test_type_mapping_and_linkpath(self):
        arc = make_archive(
            tar_entry("d", b"", typeflag=b"5"),
            tar_entry("hard", b"", typeflag=b"1", linkname="target"),
            tar_entry("soft", b"", typeflag=b"2", linkname="target"),
            tar_entry("fifo", b"", typeflag=b"6"),
            tar_entry("old", b"", typeflag=b"\x00"),
        )
        r = inspect_archive(arc.hex())
        self.assertTrue(r["ok"], r)
        types = {e["path"]: e["type"] for e in r["entries"]}
        self.assertEqual(types["d"], "dir")
        self.assertEqual(types["hard"], "hardlink")
        self.assertEqual(types["soft"], "symlink")
        self.assertEqual(types["fifo"], "other")
        self.assertEqual(types["old"], "file")
        hard = next(e for e in r["entries"] if e["path"] == "hard")
        self.assertEqual(hard["linkpath"], "target")
        non_link = next(e for e in r["entries"] if e["path"] == "d")
        self.assertIsNone(non_link["linkpath"])


class TestPaxExtendedHeaders(unittest.TestCase):
    def test_pax_x_overrides_single_entry(self):
        x = pax_header([("path", "deep/dir/long.txt"), ("uid", "2000")])
        arc = make_archive(x, tar_entry("short.txt", b"data"))
        r = inspect_archive(arc.hex())
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(r["entries"]), 1)  # 扩展头自身不入 entries
        e = r["entries"][0]
        self.assertEqual(e["path"], "deep/dir/long.txt")
        self.assertEqual(e["uid"], 2000)
        self.assertEqual(e["size"], 4)  # 头部 size 仍生效
        self.assertEqual(e["pax_keys"], ["path", "uid"])

    def test_pax_g_is_global_and_cumulative(self):
        g = pax_header([("gid", "1000")], typeflag=b"g", name="pax_g")
        arc = make_archive(g, tar_entry("a", b""), tar_entry("b", b""))
        r = inspect_archive(arc.hex())
        self.assertTrue(r["ok"], r)
        self.assertEqual([e["gid"] for e in r["entries"]], [1000, 1000])
        self.assertEqual([e["pax_keys"] for e in r["entries"]],
                         [["gid"], ["gid"]])

    def test_local_x_takes_precedence_over_global_g(self):
        g = pax_header([("gid", "1000"), ("uid", "9")],
                       typeflag=b"g", name="pax_g")
        x = pax_header([("uid", "2000"), ("size", "77")])
        arc = make_archive(g, x, tar_entry("a", b""))
        r = inspect_archive(arc.hex())
        e = r["entries"][0]
        self.assertEqual(e["gid"], 1000)
        self.assertEqual(e["uid"], 2000)
        self.assertEqual(e["size"], 77)
        self.assertEqual(e["pax_keys"], ["gid", "size", "uid"])
        # x 头只作用于紧随其后的一个条目
        r2 = inspect_archive(make_archive(
            g, x, tar_entry("a", b""), tar_entry("b", b"")).hex())
        second = r2["entries"][1]
        self.assertEqual(second["uid"], 9)       # 仅剩全局作用域
        self.assertEqual(second["pax_keys"], ["gid", "uid"])

    def test_pax_linkpath_override(self):
        x = pax_header([("linkpath", "new/target")])
        arc = make_archive(x, tar_entry("lnk", b"", typeflag=b"2",
                                        linkname="old/target"))
        r = inspect_archive(arc.hex())
        self.assertEqual(r["entries"][0]["linkpath"], "new/target")
        self.assertEqual(r["entries"][0]["pax_keys"], ["linkpath"])

    def test_pax_unknown_keys_ignored(self):
        x = pax_header([("atime", "1234567890"),
                        ("SCHILY.xattr.user.foo", "bar"),
                        ("path", "renamed")])
        r = inspect_archive(make_archive(x, tar_entry("a", b"")).hex())
        self.assertEqual(r["entries"][0]["path"], "renamed")
        self.assertEqual(r["entries"][0]["pax_keys"], ["path"])

    def test_invalid_pax_record_length(self):
        payload = b"99 path=boom\n"  # 声明长度超出实际数据
        arc = make_archive(tar_entry("pax", payload, typeflag=b"x"),
                           tar_entry("a", b""))
        r = inspect_archive(arc.hex())
        self.assertEqual(r["error_code"], INVALID_PAX)

    def test_invalid_pax_numeric_value(self):
        payload = b"10 size=abc\n"
        arc = make_archive(tar_entry("pax", payload, typeflag=b"x"),
                           tar_entry("a", b""))
        r = inspect_archive(arc.hex())
        self.assertEqual(r["error_code"], INVALID_PAX)


class TestSecurityDiagnostics(unittest.TestCase):
    def test_absolute_path(self):
        r = inspect_archive(make_archive(tar_entry("/etc/shadow", b"")).hex())
        self.assertIn(ABSOLUTE_PATH, r["diagnostics"])

    def test_path_traversal(self):
        r = inspect_archive(
            make_archive(tar_entry("../escape.txt", b"")).hex())
        self.assertIn(PATH_TRAVERSAL, r["diagnostics"])
        r2 = inspect_archive(
            make_archive(tar_entry("a/../../b", b"")).hex())
        self.assertIn(PATH_TRAVERSAL, r2["diagnostics"])
        # 含 .. 但不越界的路径不告警
        r3 = inspect_archive(
            make_archive(tar_entry("a/../b", b"")).hex())
        self.assertNotIn(PATH_TRAVERSAL, r3["diagnostics"])

    def test_symlink_absolute_escape(self):
        r = inspect_archive(make_archive(
            tar_entry("lnk", b"", typeflag=b"2", linkname="/etc/passwd")).hex())
        self.assertIn(LINK_ESCAPE, r["diagnostics"])

    def test_symlink_relative_escape(self):
        r = inspect_archive(make_archive(
            tar_entry("app/lnk", b"", typeflag=b"2",
                      linkname="../../etc/passwd")).hex())
        self.assertIn(LINK_ESCAPE, r["diagnostics"])

    def test_benign_symlink_no_escape(self):
        r = inspect_archive(make_archive(
            tar_entry("app/lnk", b"", typeflag=b"2",
                      linkname="../conf/app.cfg")).hex())
        self.assertNotIn(LINK_ESCAPE, r["diagnostics"])

    def test_hardlink_escape(self):
        r = inspect_archive(make_archive(
            tar_entry("hl", b"", typeflag=b"1", linkname="/etc/hosts")).hex())
        self.assertIn(LINK_ESCAPE, r["diagnostics"])

    def test_duplicate_normalized_path(self):
        r = inspect_archive(make_archive(
            tar_entry("a/b/../c", b""),
            tar_entry("a/c", b""),
        ).hex())
        self.assertIn(DUPLICATE_PATH, r["diagnostics"])

    def test_missing_eof_blocks(self):
        # 仅一个全零块
        arc = tar_entry("a", b"") + ZERO
        r = inspect_archive(arc.hex())
        self.assertIn(MISSING_EOF_BLOCKS, r["diagnostics"])
        # 完全没有全零块
        arc2 = tar_entry("a", b"")
        r2 = inspect_archive(arc2.hex())
        self.assertIn(MISSING_EOF_BLOCKS, r2["diagnostics"])
        # 正确的双零块不告警
        r3 = inspect_archive(make_archive(tar_entry("a", b"")).hex())
        self.assertNotIn(MISSING_EOF_BLOCKS, r3["diagnostics"])

    def test_diagnostics_sorted_and_deduped(self):
        r = inspect_archive(make_archive(
            tar_entry("../x", b""),
            tar_entry("../x", b""),
        ).hex())
        self.assertEqual(r["diagnostics"],
                         sorted(set(r["diagnostics"])))
        self.assertIn(PATH_TRAVERSAL, r["diagnostics"])
        self.assertIn(DUPLICATE_PATH, r["diagnostics"])


class TestStructuralErrors(unittest.TestCase):
    def test_invalid_hex(self):
        r = inspect_archive("zzzz")
        self.assertEqual(r["error_code"], INVALID_HEX)

    def test_unaligned_archive(self):
        r = inspect_archive((b"\x00" * 100).hex())
        self.assertEqual(r["error_code"], UNALIGNED_ARCHIVE)

    def test_truncated_archive_data(self):
        # 声明 1024 字节数据（2 块），实际只给 1 块且无 EOF 块
        hdr = tar_header("big.bin", size=1024)
        r = inspect_archive((hdr + b"\x00" * BLOCK).hex())
        self.assertEqual(r["error_code"], TRUNCATED_ARCHIVE)

    def test_truncated_header(self):
        # 声明 10 字节数据（1 块），头部之后没有任何数据块
        hdr = tar_header("big.bin", size=10)
        r = inspect_archive(hdr.hex())
        self.assertEqual(r["error_code"], TRUNCATED_ARCHIVE)

    def test_zero_block_inside_data_region_is_truncation(self):
        # 声明 2 个数据块但实际只有 1 块：该全零块属于数据区，
        # 不得被误判为 EOF 结束块
        hdr = tar_header("big.bin", size=BLOCK * 2)
        r = inspect_archive((hdr + ZERO).hex())
        self.assertEqual(r["error_code"], TRUNCATED_ARCHIVE)


class TestScenarioAndContract(unittest.TestCase):
    def test_run_scenario_multiple_ops(self):
        good = make_archive(tar_entry("a", b"")).hex()
        bad = "zz"
        results = run_scenario([
            {"op": "inspect_archive", "hex": good},
            {"op": "inspect_archive", "hex": bad,
             "allow_signed_checksum": True},
        ])
        self.assertTrue(results[0]["ok"])
        self.assertFalse(results[1]["ok"])
        self.assertEqual(results[1]["error_code"], INVALID_HEX)


class TestTarhdrCli(unittest.TestCase):
    def _run_cli(self, *paths):
        return subprocess.run(
            [sys.executable, "-B", "tarhdr_check.py", *paths],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )

    def test_basic_archive(self):
        proc = self._run_cli("fixtures/basic_tarhdr.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(len(r0["entries"]), 1)
        self.assertEqual(r0["entries"][0]["path"], "hello.txt")
        self.assertEqual(r0["entries"][0]["size"], 5)

    def test_strict_fixture_pax_checksum_and_diagnostics(self):
        proc = self._run_cli("fixtures/strict_tarhdr.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        good, corrupt = rep["results"]
        # PAX x/g 覆盖、prefix 拼接、链接逃逸
        self.assertEqual([e["path"] for e in good["entries"]],
                         ["deep/dir/long_name_via_pax.txt",
                          "pkg/sub/file.bin", "app/lnk"])
        self.assertEqual(good["entries"][0]["pax_keys"],
                         ["gid", "path", "uid"])
        self.assertEqual(good["entries"][0]["uid"], 2000)
        self.assertEqual(good["entries"][1]["path"], "pkg/sub/file.bin")
        self.assertEqual(good["entries"][2]["linkpath"],
                         "../../etc/passwd")
        self.assertEqual(good["diagnostics"], ["LINK_ESCAPE"])
        # 损坏校验和必须致命
        self.assertFalse(corrupt["ok"])
        self.assertEqual(corrupt["error_code"], BAD_CHECKSUM)

    def test_no_args_exit_2(self):
        proc = self._run_cli()
        self.assertEqual(proc.returncode, 2)

    def test_invalid_schema_exit_1(self):
        bad = ROOT / "fixtures" / "_tmp_bad_schema.json"
        bad.write_text(json.dumps({"name": "x", "operations": []}),
                       encoding="utf-8")
        try:
            proc = self._run_cli("fixtures/_tmp_bad_schema.json")
            self.assertEqual(proc.returncode, 1)
            rep = json.loads(proc.stdout)[0]
            self.assertFalse(rep["valid"])
        finally:
            bad.unlink()


if __name__ == "__main__":
    unittest.main()
