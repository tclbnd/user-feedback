import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import wpkbuild as W

ROOT = Path(__file__).resolve().parent.parent
BIN = os.environ.get("WALPACK_BIN", str(ROOT / "walpack"))


_TMPDIR = os.environ.get("TMPDIR", tempfile.gettempdir())
_COUNTER = [0]


def run(data):
    _COUNTER[0] += 1
    p = os.path.join(_TMPDIR, "wpk_spec_%d_%d.wpk" % (os.getpid(), _COUNTER[0]))
    with open(p, "wb") as f:
        f.write(data)
    try:
        r = subprocess.run([BIN, "decode", p], capture_output=True, text=True)
    finally:
        try:
            os.remove(p)
        except OSError:
            pass
    assert "Sanitizer" not in r.stderr, r.stderr
    assert "runtime error" not in r.stderr, r.stderr
    if r.returncode == 0:
        return 0, json.loads(r.stdout)
    assert r.returncode == 1, (r.returncode, r.stdout, r.stderr)
    return 1, json.loads(r.stdout)


class Base(unittest.TestCase):
    def expect(self, arch, code):
        rc, d = run(arch.build() if hasattr(arch, "build") else arch)
        self.assertEqual(rc, 1, d)
        self.assertFalse(d["ok"])
        self.assertEqual(d["error"], code)

    def ok(self, arch, segs=None, recs=None, lsn=None):
        rc, d = run(arch.build() if hasattr(arch, "build") else arch)
        self.assertEqual(rc, 0, d)
        self.assertTrue(d["ok"])
        if segs is not None:
            self.assertEqual(d["segments"], segs)
        if recs is not None:
            self.assertEqual(d["records"], recs)
        if lsn is not None:
            self.assertEqual(d["last_lsn"], lsn)
        return d


class HeaderTests(Base):
    def test_bad_magic(self):
        a = W.simple_archive(); a.magic = b"XXXX"; self.expect(a, "BAD_MAGIC")

    def test_bad_version(self):
        for v in (0, 3, 5, 4000):
            a = W.simple_archive(); a.version = v; self.expect(a, "BAD_VERSION")

    def test_bad_flags(self):
        for f in (2, 4, 8, 0x8000, 0xFFFF):
            a = W.simple_archive(); a.hdr_flags = f; self.expect(a, "BAD_FLAGS")

    def test_bad_seg_count(self):
        a = W.simple_archive(); a.hdr_seg_count = 0; self.expect(a, "BAD_HEADER")
        a = W.simple_archive(); a.hdr_seg_count = 2049; self.expect(a, "BAD_HEADER")

    def test_bad_reserved(self):
        a = W.simple_archive(); a.hdr_reserved = 1; self.expect(a, "BAD_HEADER")

    def test_bad_header_crc(self):
        a = W.simple_archive(); a.hdr_crc = 0x12345678; self.expect(a, "BAD_CRC")

    def test_index_offset_below_header(self):
        for o in (0, 1, 31):
            a = W.simple_archive(); a.index_offset = o; self.expect(a, "BAD_INDEX")

    def test_index_offset_out_of_range(self):
        a = W.simple_archive(); n = len(a.build()); a.index_offset = n + 1000; self.expect(a, "BAD_INDEX")

    def test_index_len_mismatch(self):
        a = W.simple_archive(); a.index_len = 33; self.expect(a, "BAD_INDEX")
        a = W.simple_archive(); a.index_len = 0; self.expect(a, "BAD_INDEX")

    def test_trailing_data(self):
        a = W.simple_archive(); a.extra = b"\x00\x00\x00"; self.expect(a, "TRAILING_DATA")
        a = W.simple_archive(); a.extra = b"junk"; self.expect(a, "TRAILING_DATA")

    def test_truncated_below_header(self):
        self.expect(b"WPK4" + b"\x00" * 10, "TRUNCATED")
        self.expect(b"", "TRUNCATED")

    def test_truncated_index(self):
        self.expect(W.simple_archive().build()[:-1], "TRUNCATED")


class IndexTests(Base):
    def test_lsn_first_below_one(self):
        a = W.simple_archive(); a.idx_first[0] = 0; a.idx_last[0] = 1; self.expect(a, "BAD_LSN")

    def test_lsn_first_gt_last(self):
        a = W.simple_archive(); a.idx_first[0] = 9; a.idx_last[0] = 3; self.expect(a, "BAD_LSN")

    def test_lsn_segment_gap(self):
        a = W.simple_archive(nseg=2); a.idx_first[1] = 1; self.expect(a, "BAD_LSN")

    def test_comp_len_out_of_range(self):
        a = W.simple_archive(); a.idx_comp_len[0] = 0; self.expect(a, "BAD_LENGTH")
        a = W.simple_archive(); a.idx_comp_len[0] = 1048577; self.expect(a, "BAD_LENGTH")

    def test_uncomp_len_out_of_range(self):
        a = W.simple_archive(); a.idx_uncomp_len[0] = 0; self.expect(a, "BAD_LENGTH")
        a = W.simple_archive(); a.idx_uncomp_len[0] = 1048577; self.expect(a, "BAD_LENGTH")

    def test_raw_length_mismatch(self):
        a = W.simple_archive(); a.idx_uncomp_len[0] = 5; self.expect(a, "BAD_LENGTH")

    def test_bomb_limit(self):
        a = W.simple_archive(codec=1)
        a.idx_comp_len[0] = 1; a.idx_uncomp_len[0] = 33; self.expect(a, "BOMB_LIMIT")

    def test_bad_codec(self):
        a = W.simple_archive(); a.idx_codec[0] = 2; self.expect(a, "BAD_CODEC")

    def test_bad_rec_count(self):
        a = W.simple_archive(); a.idx_rec[0] = 0; self.expect(a, "BAD_INDEX")
        a = W.simple_archive(); a.idx_rec[0] = 8193; self.expect(a, "BAD_INDEX")

    def test_offset_overlap(self):
        a = W.simple_archive(nseg=2); a.seg_off[1] = 32; self.expect(a, "BAD_OFFSET")

    def test_offset_gap(self):
        a = W.simple_archive(nseg=2)
        a.seg_off[1] = 32 + 20 + 40 + 100  # leave a hole before segment 1
        self.expect(a, "BAD_OFFSET")

    def test_offset_first_not_32(self):
        a = W.simple_archive(); a.seg_off[0] = 40; self.expect(a, "BAD_OFFSET")

    def test_offset_out_of_bounds(self):
        a = W.simple_archive(); a.seg_off[0] = 0xFFFFFFF0; self.expect(a, "BAD_OFFSET")


class CodecTests(Base):
    def test_lz_when_disabled(self):
        a = W.simple_archive(codec=1, flags=0); self.expect(a, "BAD_CODEC")

    def test_lz_literals_valid(self):
        self.ok(W.simple_archive(nseg=2, recs_per_seg=3, codec=1), segs=2, recs=6)


class SegmentTests(Base):
    def test_bad_seg_magic(self):
        data = bytearray(W.simple_archive().build())
        data[32:36] = b"XXXX"
        self.expect(bytes(data), "BAD_SEG_MAGIC")

    def test_bad_seg_id(self):
        data = bytearray(W.simple_archive().build())
        data[36:40] = W.struct.pack("<I", 5)
        self.expect(bytes(data), "BAD_SEG_HEADER")

    def test_bad_seg_reserved(self):
        data = bytearray(W.simple_archive().build())
        data[40:44] = W.struct.pack("<I", 1)
        self.expect(bytes(data), "BAD_SEG_HEADER")

    def test_index_mismatch_uncomp(self):
        data = bytearray(W.simple_archive().build())
        data[44:48] = W.struct.pack("<I", 999)
        self.expect(bytes(data), "INDEX_MISMATCH")

    def test_payload_crc_corrupt(self):
        a = W.simple_archive(); a.seg_crc[0] = 0; self.expect(a, "BAD_CRC")


class LzTests(Base):
    def make(self, comp):
        raw = W.Rec(0, 1, "k", b"value").pack()
        a = W.simple_archive(codec=1, flags=1)
        a.segments[0].comp = comp
        return a, raw

    def test_backreference_before_output(self):
        a, raw = self.make(bytes([0x01, 0xFF, 0xFF]))
        a.idx_comp_len[0] = 3
        a.idx_uncomp_len[0] = 5
        a.seg_uncomp_len[0] = 5
        a.seg_crc[0] = 0
        self.expect(a, "BAD_LZ")

    def test_truncated_input(self):
        a, raw = self.make(bytes([0x00]))
        a.idx_comp_len[0] = 1
        a.idx_uncomp_len[0] = 20
        a.seg_uncomp_len[0] = 20
        a.seg_crc[0] = 0
        self.expect(a, "BAD_LZ")

    def test_unconsumed_input(self):
        raw = W.Rec(0, 1, "k", b"value").pack()
        comp = W.lz_literals(raw) + b"\x00"
        a, _ = self.make(comp)
        a.idx_comp_len[0] = len(comp)
        a.idx_uncomp_len[0] = len(raw)
        a.seg_uncomp_len[0] = len(raw)
        a.seg_crc[0] = W.crc(raw)
        self.expect(a, "BAD_LZ")


class RecordTests(Base):
    def single(self, rec):
        return W.Archive([W.Segment(0, [rec], 1)])

    def test_bad_op(self):
        for op in (0, 4, 255):
            self.expect(self.single(W.Rec(0, op, "k", b"v")), "BAD_OP")

    def test_bad_key_len(self):
        self.expect(self.single(W.Rec(0, 1, b"", b"v")), "BAD_RECORD")

    def test_put_value_bounds(self):
        self.expect(self.single(W.Rec(0, 1, "k", b"")), "BAD_RECORD")

    def test_del_value_must_be_zero(self):
        self.expect(self.single(W.Rec(0, 2, "k", b"x")), "BAD_RECORD")

    def test_chkpt_value_must_be_eight(self):
        self.expect(self.single(W.Rec(0, 3, "k", b"1234567")), "BAD_RECORD")

    def test_bad_utf8_overlong(self):
        self.expect(self.single(W.Rec(0, 1, b"\xc0\xaf", b"v")), "BAD_UTF8")

    def test_bad_utf8_surrogate(self):
        self.expect(self.single(W.Rec(0, 1, b"\xed\xa0\x80", b"v")), "BAD_UTF8")

    def test_bad_utf8_too_high(self):
        self.expect(self.single(W.Rec(0, 1, b"\xf4\x90\x80\x80", b"v")), "BAD_UTF8")

    def test_bad_utf8_nul(self):
        self.expect(self.single(W.Rec(0, 1, b"a\x00b", b"v")), "BAD_UTF8")

    def test_first_delta_must_be_zero(self):
        self.expect(self.single(W.Rec(1, 1, "k", b"v")), "BAD_LSN")

    def test_trailing_record_bytes(self):
        # Decoded payload is one two-byte tail longer than the record stream;
        # index, segment header and CRC all agree, so only record parsing can
        # catch the unconsumed bytes.
        rec = W.Rec(0, 1, "k", b"v")
        raw = rec.pack() + b"zz"
        a = W.simple_archive(codec=1, flags=1)
        a.segments[0].records = [rec]
        a.segments[0].first_lsn = 1
        a.segments[0].comp = W.lz_literals(raw)
        a.idx_uncomp_len[0] = len(raw)
        a.seg_uncomp_len[0] = len(raw)
        a.seg_crc[0] = W.crc(raw)
        self.expect(a, "TRAILING_RECORD")


class ValidTests(Base):
    def test_multi_segment_raw(self):
        d = self.ok(W.simple_archive(nseg=5, recs_per_seg=4), segs=5, recs=20)
        self.assertEqual(d["last_lsn"], 20)

    def test_multi_segment_lz(self):
        d = self.ok(W.simple_archive(nseg=4, recs_per_seg=3, codec=1), segs=4, recs=12)
        self.assertEqual(d["last_lsn"], 12)

    def test_mixed_ops(self):
        recs = [
            W.Rec(0, 1, "alpha", b"payload"),
            W.Rec(5, 2, "beta", b""),
            W.Rec(2, 3, "chk", b"12345678"),
        ]
        a = W.Archive([W.Segment(0, recs, 100)])
        d = self.ok(a, segs=1, recs=3, lsn=107)
        self.assertEqual(d["total_bytes"], 5 + 7 + 4 + 3 + 8)


if __name__ == "__main__":
    unittest.main()
