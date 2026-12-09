import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

BIN = Path("./ziphard").resolve()


def make_archive(entries):
    out = bytearray(b"ZPHD01\x00\x00")
    cd = bytearray()
    for name, codec, raw, comp in entries:
        nb = name.encode("utf-8")
        crc = zlib.crc32(raw) & 0xFFFFFFFF
        off = len(out)
        out += struct.pack("<4sBBHIIII", b"LFH1", codec, 0, len(nb), len(raw), len(comp), crc, 0)
        out += nb + comp
        cd += struct.pack("<4sBBHIIIQI", b"CDH1", codec, 0, len(nb), len(raw), len(comp), crc, off, 0)
        cd += nb
    cd_off = len(out)
    out += cd
    out += struct.pack("<4sIQII", b"ZPEO", len(entries), cd_off, len(cd), 0)
    return bytes(out)


class TestBasic(unittest.TestCase):
    def test_valid_raw_and_lz77(self):
        # literal "abc" (tag=2), then match len=6 (tag=0x80|3=0x83), dist=3 -> "abcabcabc"
        comp = bytes([2]) + b"abc" + bytes([0x83, 0, 3])
        blob = make_archive([
            ("dir/hello.txt", 0, b"hello world", b"hello world"),
            ("dir/rep.txt", 1, b"abcabcabc", comp),
        ])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ok.zph"
            p.write_bytes(blob)
            r = subprocess.run([str(BIN), "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"])
            self.assertEqual(d["entries"], 2)
            self.assertEqual(d["raw_bytes"], 20)

    def test_bad_magic(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.zph"
            p.write_bytes(b"NOPE0000" + b"\x00" * 32)
            r = subprocess.run([str(BIN), "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertEqual(json.loads(r.stdout)["error"], "BAD_MAGIC")


def fnv1a(chunks):
    h = 0xCBF29CE484222325
    for data in chunks:
        for b in data:
            h ^= b
            h = (h * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return "%016x" % h


def build(entries, eocd=None, cd_size_delta=0, entry_count=None):
    """entries: list of dicts with keys name(bytes), codec, raw, comp, crc,
    loff, lfh(dict of LFH field overrides), cdh(dict of CDH field overrides)."""
    out = bytearray(b"ZPHD01\x00\x00")
    cd = bytearray()
    for e in entries:
        nb, codec, raw, comp = e["name"], e["codec"], e["raw"], e["comp"]
        crc = zlib.crc32(raw) & 0xFFFFFFFF if e.get("crc") is None else e["crc"]
        off = len(out) if e.get("loff") is None else e["loff"]
        lf = dict(sig=b"LFH1", codec=codec, res=0, nlen=len(nb), rlen=len(raw),
                  clen=len(comp), crc=crc, res2=0, name=nb)
        lf.update(e.get("lfh", {}))
        if off >= len(out):
            out += b"\x00" * (off - len(out))
        else:
            del out[off:]
        out += struct.pack("<4sBBHIIII", lf["sig"], lf["codec"], lf["res"], lf["nlen"],
                           lf["rlen"], lf["clen"], lf["crc"], lf["res2"]) + lf["name"] + comp
        ch = dict(sig=b"CDH1", codec=codec, res=0, nlen=len(nb), rlen=len(raw),
                  clen=len(comp), crc=crc, loff=off, res2=0, name=nb)
        ch.update(e.get("cdh", {}))
        cd += struct.pack("<4sBBHIIIQI", ch["sig"], ch["codec"], ch["res"], ch["nlen"],
                          ch["rlen"], ch["clen"], ch["crc"], ch["loff"], ch["res2"]) + ch["name"]
    cd_off = len(out)
    out += cd
    eo = dict(magic=b"ZPEO", count=len(entries) if entry_count is None else entry_count,
              cd_off=cd_off, cd_size=len(cd) + cd_size_delta, flags=0)
    eo.update(eocd or {})
    out += struct.pack("<4sIQII", eo["magic"], eo["count"], eo["cd_off"], eo["cd_size"], eo["flags"])
    return bytes(out)


def ent(name, codec=0, raw=b"z", comp=None, **kw):
    if isinstance(name, str):
        name = name.encode()
    if comp is None:
        comp = raw
    d = dict(name=name, codec=codec, raw=raw, comp=comp)
    d.update(kw)
    return d


class TestAdversarial(unittest.TestCase):
    def decode(self, blob):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "t.zph"
            p.write_bytes(blob)
            r = subprocess.run([str(BIN), "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.stderr, "")
            return r.returncode, json.loads(r.stdout)

    def expect_err(self, blob, code):
        rc, d = self.decode(blob)
        self.assertEqual(rc, 1, d)
        self.assertEqual(d.get("error"), code, d)

    def expect_ok(self, blob):
        rc, d = self.decode(blob)
        self.assertEqual(rc, 0, d)
        self.assertTrue(d.get("ok"), d)
        return d

    # ---- digest correctness ----
    def test_digest_fnv1a(self):
        blob = build([ent("a/x.bin", 0, b"hello"), ent("B.bin", 0, b"world!")])
        d = self.expect_ok(blob)
        want = fnv1a([b"a/x.bin", b"\x00", b"hello", b"B.bin", b"\x00", b"world!"])
        self.assertEqual(d["digest"], want)
        self.assertEqual(d["raw_bytes"], 11)

    # ---- header / EOCD ----
    def test_truncated(self):
        self.expect_err(b"ZPHD01\x00\x00" + b"\x00" * 10, "TRUNCATED")

    def test_trailing_data_after_eocd(self):
        self.expect_err(build([ent("a")]) + b"GARBAGE", "TRAILING_DATA")

    def test_bad_header_no_eocd(self):
        blob = bytearray(build([ent("a")]))
        blob[-24:-20] = b"XXXX"
        self.expect_err(bytes(blob), "BAD_HEADER")

    def test_eocd_flags(self):
        self.expect_err(build([ent("a")], eocd={"flags": 1}), "BAD_HEADER")

    def test_eocd_count_zero(self):
        self.expect_err(build([ent("a")], entry_count=0), "BAD_HEADER")

    def test_eocd_count_too_big(self):
        self.expect_err(build([ent("a")], entry_count=65537), "BAD_HEADER")

    def test_cd_gap_trailing(self):
        self.expect_err(build([ent("a")], cd_size_delta=-5), "TRAILING_DATA")

    def test_cd_overrun(self):
        self.expect_err(build([ent("a")], cd_size_delta=5), "BAD_OFFSET")

    def test_cd_offset_low(self):
        self.expect_err(build([ent("a")], eocd={"cd_off": 4}), "BAD_OFFSET")

    def test_cd_unconsumed_byte(self):
        blob = bytearray(build([ent("a")]))
        cd_off = struct.unpack("<Q", blob[-24 + 8:-24 + 16])[0]
        cd_size = struct.unpack("<I", blob[-24 + 16:-24 + 20])[0]
        tail = blob[-24:]
        del blob[-24:]
        blob += b"\x00"
        blob += struct.pack("<4sIQII", b"ZPEO", 1, cd_off, cd_size + 1, 0)
        self.assertEqual(len(tail), 24)
        self.expect_err(bytes(blob), "BAD_HEADER")

    def test_cd_truncated(self):
        blob = build([ent("a")])
        cd_off = struct.unpack("<Q", blob[-24 + 8:-24 + 16])[0]
        out = blob[:cd_off] + blob[cd_off:cd_off + 10]
        out += struct.pack("<4sIQII", b"ZPEO", 1, cd_off, 10, 0)
        self.expect_err(out, "TRUNCATED")

    # ---- CDH fields ----
    def test_cdh_sig(self):
        blob = bytearray(build([ent("a")]))
        cd_off = struct.unpack("<Q", blob[-24 + 8:-24 + 16])[0]
        blob[cd_off:cd_off + 4] = b"XXXX"
        self.expect_err(bytes(blob), "BAD_HEADER")

    def test_bad_codec(self):
        self.expect_err(build([ent("a", cdh={"codec": 3}, lfh={"codec": 3})]), "BAD_CODEC")

    def test_cdh_reserved(self):
        self.expect_err(build([ent("a", cdh={"res": 1})]), "BAD_HEADER")

    def test_cdh_reserved2(self):
        self.expect_err(build([ent("a", cdh={"res2": 1})]), "BAD_HEADER")

    def test_name_len_zero(self):
        self.expect_err(build([ent("a", cdh={"nlen": 0})]), "UNSAFE_PATH")

    def test_raw_quota(self):
        self.expect_err(build([ent("a", cdh={"rlen": 4194305})]), "BOMB_LIMIT")

    def test_comp_quota(self):
        self.expect_err(build([ent("a", cdh={"clen": 8388609})]), "BOMB_LIMIT")

    def test_total_quota(self):
        self.expect_err(build([ent("f%d" % i, cdh={"rlen": 4194304}) for i in range(17)]),
                        "BOMB_LIMIT")

    # ---- paths ----
    def test_unsafe_paths(self):
        for nm in ["../x", "a/../b", "a/./b", ".", "..", "/abs", "trail/", "a//b",
                   "back\\slash", "c:drive", "ctrl\x01x", "del\x7fx"]:
            self.expect_err(build([ent(nm)]), "UNSAFE_PATH")
        self.expect_err(build([ent(b"a\x00b")]), "UNSAFE_PATH")
        self.expect_err(build([ent(b"\xff\xfe")]), "UNSAFE_PATH")
        self.expect_err(build([ent(b"\xc0\xaf")]), "UNSAFE_PATH")      # overlong
        self.expect_err(build([ent(b"\xed\xa0\x80")]), "UNSAFE_PATH")  # surrogate

    def test_valid_utf8_name(self):
        self.expect_ok(build([ent("目录/文件.txt".encode())]))

    def test_duplicate_path_case(self):
        self.expect_err(build([ent("Foo.txt", raw=b"a"), ent("foo.TXT", raw=b"b")]),
                        "DUPLICATE_PATH")

    def test_no_false_duplicate(self):
        self.expect_ok(build([ent("foo.txt", raw=b"a"), ent("foo.tx", raw=b"b")]))

    # ---- intervals / overlap ----
    def test_overlap_bomb(self):
        blob = bytearray(build([ent("a", raw=b"zzzz"), ent("b", raw=b"y")]))
        cd_off = struct.unpack("<Q", blob[-24 + 8:-24 + 16])[0]
        second = cd_off + 32 + 1  # first CDH is 32B + 1B name
        blob[second + 20:second + 28] = struct.pack("<Q", 8)
        self.expect_err(bytes(blob), "OVERLAP_BOMB")

    def test_local_offset_past_cd(self):
        blob = bytearray(build([ent("a")]))
        cd_off = struct.unpack("<Q", blob[-24 + 8:-24 + 16])[0]
        blob[cd_off + 20:cd_off + 28] = struct.pack("<Q", cd_off)
        self.expect_err(bytes(blob), "BAD_OFFSET")

    def test_local_offset_under_8(self):
        blob = bytearray(build([ent("a")]))
        cd_off = struct.unpack("<Q", blob[-24 + 8:-24 + 16])[0]
        blob[cd_off + 20:cd_off + 28] = struct.pack("<Q", 4)
        self.expect_err(bytes(blob), "BAD_OFFSET")

    # ---- LFH vs CDH ----
    def test_meta_mismatch_crc(self):
        self.expect_err(build([ent("a", lfh={"crc": 0xDEADBEEF})]), "META_MISMATCH")

    def test_meta_mismatch_sig(self):
        self.expect_err(build([ent("a", lfh={"sig": b"XXXX"})]), "META_MISMATCH")

    def test_meta_mismatch_name(self):
        self.expect_err(build([ent("abcd", lfh={"name": b"abce"})]), "META_MISMATCH")

    def test_meta_mismatch_clen(self):
        self.expect_err(build([ent("a", lfh={"clen": 5})]), "META_MISMATCH")

    # ---- bitstream ----
    def test_raw_len_mismatch(self):
        self.expect_err(build([ent("a", raw=b"zz", cdh={"clen": 1}, lfh={"clen": 1})]),
                        "BAD_BITSTREAM")

    def test_lz77_dist_zero(self):
        comp = bytes([0]) + b"a" + bytes([0x80, 0, 0])
        self.expect_err(build([ent("a", 1, b"aaaa", comp)]), "BAD_BITSTREAM")

    def test_lz77_dist_beyond_output(self):
        comp = bytes([0]) + b"a" + bytes([0x80, 0, 5])
        self.expect_err(build([ent("a", 1, b"aaaa", comp)]), "BAD_BITSTREAM")

    def test_lz77_dist_beyond_window(self):
        comp = bytes([0]) + b"a" + bytes([0x80, 0x80, 0x01])  # dist = 32769
        self.expect_err(build([ent("a", 1, b"aaaa", comp)]), "BAD_BITSTREAM")

    def test_lz77_trailing_input(self):
        comp = bytes([0]) + b"a" + bytes([0]) + b"b" + bytes([0])
        self.expect_err(build([ent("a", 1, b"ab", comp)]), "BAD_BITSTREAM")

    def test_lz77_output_short(self):
        self.expect_err(build([ent("a", 1, b"aaaa", bytes([0]) + b"a")]), "BAD_BITSTREAM")

    def test_lz77_output_overrun(self):
        self.expect_err(build([ent("a", 1, b"abc", bytes([3]) + b"abcd")]), "BAD_BITSTREAM")

    def test_lz77_overlap_match_ok(self):
        comp = bytes([0]) + b"a" + bytes([0x80 | 7, 0, 1])  # 'a' + match len 10 dist 1
        d = self.expect_ok(build([ent("f", 1, b"a" * 11, comp)]))
        self.assertEqual(d["raw_bytes"], 11)

    def test_bad_crc(self):
        self.expect_err(build([ent("a", raw=b"zz", crc=0x12345678)]), "BAD_CRC")


if __name__ == "__main__":
    unittest.main()
