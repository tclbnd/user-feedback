import json
import os
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = Path(os.environ.get("DIFFPACK_BIN", ROOT / "diffpack"))


def crc(b):
    return zlib.crc32(b) & 0xFFFFFFFF


def vi(v):
    """Encode an unsigned LEB128 value (canonical)."""
    out = bytearray()
    while v >= 0x80:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)
    return bytes(out)


def lz_literals(data):
    """Build an all-literal LZ77 bit stream."""
    out = bytearray()
    i = 0
    while i < len(data):
        take = data[i:i + 8]
        out.append(0)          # all eight bits are literal
        out += take
        i += 8
    return bytes(out)


def lz_mixed(ctrl, tokens_and_literals):
    """Assemble a raw LZ77 body from a control byte and a body."""
    return bytes([ctrl]) + bytes(tokens_and_literals)


def hdr(magic=b"DFP2", version=2, flags=0, patch_count=1, base_len=64,
        max_target=65536, max_total=65536, reserved=0, fix_crc=True):
    body = magic + struct.pack("<HHIIIII", version, flags, patch_count,
                               base_len, max_target, max_total, reserved)
    c = crc(body) if fix_crc else 0
    return body + struct.pack("<I", c)


def base_block(data, magic=b"DBAS", length=None, crcval=None):
    length = len(data) if length is None else length
    crcval = crc(data) if crcval is None else crcval
    return magic + struct.pack("<II", length, crcval) + data


def patch_rec(magic=b"DPAT", codec=0, reserved=0, version_id=1, parent_id=0,
              op_count=1, ops=b"", ins_comp=b"", ins_raw_len=None,
              target_len=1, target_crc=0,
              ops_len=None, ins_comp_len=None):
    """Build a single patch record; target_crc goes straight into the header."""
    ops_len = len(ops) if ops_len is None else ops_len
    ins_comp_len = len(ins_comp) if ins_comp_len is None else ins_comp_len
    if ins_raw_len is None:
        ins_raw_len = len(ins_comp)
    head = magic + struct.pack("<HHIIIIIIII", codec, reserved, version_id,
                               parent_id, op_count, ops_len, ins_comp_len,
                               ins_raw_len, target_len, target_crc)
    return head + ops + ins_comp


def build(header, base, recs):
    return header + base + b"".join(recs)


class Base(unittest.TestCase):
    def run_apply(self, blob, binary=None):
        binary = binary or BIN
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.dfp"
            p.write_bytes(blob)
            r = subprocess.run([str(binary), "apply", str(p)],
                               capture_output=True, text=True, timeout=120)
        return r

    def expect_error(self, blob, code):
        r = self.run_apply(blob)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Sanitizer", r.stderr)
        try:
            d = json.loads(r.stdout)
        except Exception:
            self.fail("non-JSON output: %r / %r" % (r.stdout, r.stderr))
        self.assertEqual(d.get("error"), code, d)


# Base fixture: a 64-byte base, one valid COPY patch.
BASE = bytes(range(64))
OPS_COPY32 = bytes([0x01]) + vi(0) + vi(32)
TARGET_COPY32 = BASE[0:32]


def simple_rec(**kw):
    kw.setdefault("ops", OPS_COPY32)
    kw.setdefault("target_len", len(TARGET_COPY32))
    kw.setdefault("target_crc", crc(TARGET_COPY32))
    return patch_rec(**kw)


class TestHeader(Base):
    def test_bad_magic(self):
        self.expect_error(b"NOPE" + hdr()[4:] + base_block(BASE), "BAD_MAGIC")

    def test_bad_version_zero(self):
        self.expect_error(hdr(version=0) + base_block(BASE) + simple_rec(), "BAD_VERSION")

    def test_bad_version_high(self):
        self.expect_error(hdr(version=3) + base_block(BASE) + simple_rec(), "BAD_VERSION")

    def test_bad_flags_bit1(self):
        self.expect_error(hdr(flags=0x0002) + base_block(BASE) + simple_rec(), "BAD_FLAGS")

    def test_bad_flags_high(self):
        self.expect_error(hdr(flags=0x8000) + base_block(BASE) + simple_rec(), "BAD_FLAGS")

    def test_patch_count_zero(self):
        self.expect_error(hdr(patch_count=0) + base_block(BASE), "BAD_HEADER")

    def test_patch_count_too_big(self):
        self.expect_error(hdr(patch_count=4096) + base_block(BASE) + simple_rec(), "BAD_HEADER")

    def test_base_len_zero(self):
        self.expect_error(hdr(base_len=0) + struct.pack("<4sII", b"DBAS", 0, 0) + simple_rec(),
                          "BAD_HEADER")

    def test_base_len_too_big(self):
        self.expect_error(hdr(base_len=2000000) + base_block(BASE) + simple_rec(), "BAD_HEADER")

    def test_max_target_zero(self):
        self.expect_error(hdr(max_target=0) + base_block(BASE) + simple_rec(), "BAD_HEADER")

    def test_max_target_too_big(self):
        self.expect_error(hdr(max_target=1 << 20) + base_block(BASE) + simple_rec(), "BAD_HEADER")

    def test_max_total_zero(self):
        self.expect_error(hdr(max_total=0) + base_block(BASE) + simple_rec(), "BAD_HEADER")

    def test_max_total_too_big(self):
        self.expect_error(hdr(max_total=1 << 30) + base_block(BASE) + simple_rec(), "BAD_HEADER")

    def test_reserved_nonzero(self):
        self.expect_error(hdr(reserved=1) + base_block(BASE) + simple_rec(), "BAD_HEADER")

    def test_header_crc_bad(self):
        h = bytearray(hdr())
        h[28] ^= 0xFF
        self.expect_error(bytes(h) + base_block(BASE) + simple_rec(), "BAD_CRC")

    def test_short_file(self):
        self.expect_error(b"DFP", "TRUNCATED")

    def test_header_only_truncated(self):
        self.expect_error(hdr()[:20], "TRUNCATED")

    def test_trailing_data(self):
        self.expect_error(hdr() + base_block(BASE) + simple_rec() + b"JUNK", "TRAILING_DATA")

    def test_base_magic(self):
        self.expect_error(hdr() + base_block(BASE, magic=b"XXXX") + simple_rec(),
                          "BAD_BASE_MAGIC")

    def test_base_len_mismatch(self):
        self.expect_error(hdr() + base_block(BASE, length=65) + simple_rec(), "BAD_LENGTH")

    def test_base_crc(self):
        self.expect_error(hdr() + base_block(BASE, crcval=1) + simple_rec(), "BAD_CRC")

    def test_base_truncated(self):
        self.expect_error(hdr() + b"DBAS" + struct.pack("<II", 64, 0) + BASE[:10], "TRUNCATED")


class TestPatchHeader(Base):
    def test_patch_magic(self):
        self.expect_error(hdr() + base_block(BASE) + simple_rec(magic=b"XXXX"),
                          "BAD_PATCH_MAGIC")

    def test_codec_high(self):
        self.expect_error(hdr() + base_block(BASE) + simple_rec(codec=2), "BAD_CODEC")

    def test_codec_lz_without_flag(self):
        rec = simple_rec(codec=1, ops=OPS_COPY32, ins_comp=b"\x00hi",
                         ins_raw_len=2)
        self.expect_error(hdr(flags=0) + base_block(BASE) + rec, "BAD_CODEC")

    def test_patch_reserved(self):
        self.expect_error(hdr() + base_block(BASE) + simple_rec(reserved=1),
                          "BAD_PATCH_HEADER")

    def test_version_id_zero(self):
        self.expect_error(hdr() + base_block(BASE) + simple_rec(version_id=0), "BAD_VERSION_ID")

    def test_version_id_too_big(self):
        self.expect_error(hdr() + base_block(BASE) + simple_rec(version_id=1 << 20),
                          "BAD_VERSION_ID")

    def test_op_count_zero(self):
        self.expect_error(hdr() + base_block(BASE) + simple_rec(op_count=0), "BAD_LENGTH")

    def test_op_count_too_big(self):
        self.expect_error(hdr() + base_block(BASE) + simple_rec(op_count=65537), "BAD_LENGTH")

    def test_ops_len_zero(self):
        self.expect_error(hdr() + base_block(BASE) + simple_rec(ops=b"", ops_len=0),
                          "BAD_LENGTH")

    def test_ops_len_too_big(self):
        self.expect_error(hdr() + base_block(BASE) + simple_rec(ops_len=262145), "BAD_LENGTH")

    def test_ins_comp_len_too_big(self):
        self.expect_error(hdr() + base_block(BASE) + simple_rec(ins_comp_len=262145),
                          "BAD_LENGTH")

    def test_ins_raw_len_too_big(self):
        self.expect_error(hdr() + base_block(BASE) + simple_rec(ins_raw_len=262145),
                          "BAD_LENGTH")

    def test_raw_len_mismatch(self):
        rec = simple_rec(ins_comp=b"AB", ins_raw_len=3)
        self.expect_error(hdr() + base_block(BASE) + rec, "BAD_LENGTH")

    def test_zero_comp_nonzero_raw(self):
        self.expect_error(hdr() + base_block(BASE) + simple_rec(ins_comp=b"", ins_raw_len=2),
                          "BAD_LENGTH")

    def test_bomb_limit(self):
        # raw > comp * 32  (2 * 32 = 64; ask for 65)
        rec = simple_rec(codec=1, ins_comp=b"\x00a", ins_raw_len=65)
        self.expect_error(hdr(flags=1) + base_block(BASE) + rec, "BOMB_LIMIT")

    def test_target_len_zero(self):
        self.expect_error(hdr() + base_block(BASE) + simple_rec(target_len=0), "BAD_LENGTH")

    def test_target_len_over_max(self):
        self.expect_error(hdr(max_target=100) + base_block(BASE) + simple_rec(target_len=101),
                          "BAD_LENGTH")

    def test_target_crc_bad(self):
        self.expect_error(hdr() + base_block(BASE) + simple_rec(target_crc=0x12345678),
                          "BAD_CRC")

    def test_record_truncated(self):
        # only 20 of 40 header bytes
        self.expect_error(hdr() + base_block(BASE) + b"DPAT" + b"\x00" * 16, "TRUNCATED")

    def test_ops_body_truncated(self):
        rec = simple_rec(ops=OPS_COPY32, ops_len=len(OPS_COPY32) + 5)
        # claims 5 more bytes than present; pad with nothing -> truncation
        self.expect_error(hdr() + base_block(BASE) + rec, "TRUNCATED")


class TestVersions(Base):
    def two_recs(self, r1, r2):
        return hdr(patch_count=2) + base_block(BASE) + r1 + r2

    def test_duplicate_version(self):
        r1 = simple_rec()
        r2 = simple_rec()
        self.expect_error(self.two_recs(r1, r2), "DUP_VERSION")

    def test_missing_parent(self):
        r1 = simple_rec()
        r2 = simple_rec(version_id=2, parent_id=99)
        self.expect_error(self.two_recs(r1, r2), "MISSING_PARENT")

    def test_parent_self_cycle(self):
        r1 = simple_rec(version_id=5, parent_id=5)
        self.expect_error(hdr() + base_block(BASE) + r1, "DEP_CYCLE")

    def test_parent_forward_reference(self):
        # parent id refers to a version that appears later => missing at time of use
        r1 = simple_rec(version_id=1, parent_id=2)
        r2 = simple_rec(version_id=2, parent_id=0, ops=bytes([0x01]) + vi(0) + vi(64),
                        target_len=64, target_crc=crc(BASE))
        self.expect_error(self.two_recs(r1, r2), "MISSING_PARENT")

    def test_parent_points_to_base_zero_ok(self):
        # parent_id 0 is legal base; covered by valid test elsewhere.
        pass

    def test_expand_limit(self):
        # max_total below sum of target lengths (two 32-byte targets = 64)
        r1 = simple_rec()
        r2 = simple_rec(version_id=2, parent_id=1,
                        ops=bytes([0x03]) + vi(32), target_len=32,
                        target_crc=crc(b"\x00" * 32))
        self.expect_error(hdr(patch_count=2, max_total=33) + base_block(BASE) + r1 + r2,
                          "EXPAND_LIMIT")

    def test_version_limit(self):
        # Chain from base, each version is parent of next, and every version
        # is still needed by a *later* patch -> force >4 simultaneous.
        # Build 6 records all parented off base (v=1..6), and one final patch
        # that references each of the earlier ones so none can be freed.
        recs = []
        for i in range(1, 6):
            recs.append(simple_rec(version_id=i, parent_id=0,
                                   ops=bytes([0x01]) + vi(0) + vi(32),
                                   target_len=32, target_crc=crc(BASE[:32])))
        # final patch with parent = version 1, but that alone won't exceed.
        # To exceed residency, make a patch whose parent is version 1 while
        # versions 2..5 are retained because *they* are parents of later
        # patches.  Simulate a wide dependency: v6..v10 each parent = v1..v5.
        for i in range(6, 11):
            recs.append(simple_rec(version_id=i, parent_id=i - 5,
                                   ops=bytes([0x01]) + vi(0) + vi(32),
                                   target_len=32, target_crc=crc(BASE[:32])))
        # At the point of v10, v1..v5 must all still be live (each used by
        # v6..v10) => residency >=5 > 4.
        self.expect_error(hdr(patch_count=len(recs)) + base_block(BASE) + b"".join(recs),
                          "VERSION_LIMIT")


class TestOps(Base):
    def one(self, rec):
        return hdr() + base_block(BASE) + rec

    def test_bad_opcode(self):
        rec = simple_rec(ops=bytes([0x7F]), target_len=1, target_crc=crc(b"A"))
        self.expect_error(self.one(rec), "BAD_OPCODE")

    def test_copy_range_overflow(self):
        # src_off = 0xFFFFFFFF, len such that 32-bit wraps to a small value;
        # 64-bit check must reject.
        rec = simple_rec(ops=bytes([0x01]) + vi(0xFFFFFFFF) + vi(64),
                         target_len=64, target_crc=crc(BASE))
        self.expect_error(self.one(rec), "COPY_RANGE")

    def test_copy_range_end(self):
        # src_off 64 == parent_len, len 1 -> out of range
        rec = simple_rec(ops=bytes([0x01]) + vi(64) + vi(1),
                         target_len=1, target_crc=0)
        self.expect_error(self.one(rec), "COPY_RANGE")

    def test_copy_len_zero(self):
        rec = simple_rec(ops=bytes([0x01]) + vi(0) + vi(0),
                         target_len=1, target_crc=0)
        self.expect_error(self.one(rec), "BAD_OP_LEN")

    def test_copy_len_too_big(self):
        rec = simple_rec(ops=bytes([0x01]) + vi(0) + vi(262145),
                         target_len=1, target_crc=0)
        self.expect_error(self.one(rec), "BAD_OP_LEN")

    def test_insert_underrun(self):
        # insert 4 but ins_raw_len 0
        rec = simple_rec(ops=bytes([0x02]) + vi(4), target_len=4, target_crc=0)
        self.expect_error(self.one(rec), "INSERT_UNDERRUN")

    def test_zero_len_zero(self):
        rec = simple_rec(ops=bytes([0x03]) + vi(0), target_len=1, target_crc=0)
        self.expect_error(self.one(rec), "BAD_OP_LEN")

    def test_target_len_mismatch_short(self):
        # ops produce 32 but target_len says 33
        rec = simple_rec(ops=OPS_COPY32, target_len=33, target_crc=0)
        self.expect_error(self.one(rec), "BAD_TARGET_LEN")

    def test_target_len_mismatch_long(self):
        # ops produce 32, target_len 16 (copy overflows target)
        rec = simple_rec(ops=OPS_COPY32, target_len=16, target_crc=0)
        self.expect_error(self.one(rec), "BAD_TARGET_LEN")

    def test_op_count_undercount(self):
        # two ops but op_count=1 => trailing ops
        rec = simple_rec(op_count=1,
                         ops=bytes([0x01]) + vi(0) + vi(16) + bytes([0x03]) + vi(16),
                         target_len=32, target_crc=crc(BASE[:16] + b"\x00" * 16))
        self.expect_error(self.one(rec), "TRAILING_OPS")

    def test_op_count_overcount(self):
        # one op but op_count=2 => truncated
        rec = simple_rec(op_count=2, ops=bytes([0x03]) + vi(32),
                         target_len=32, target_crc=crc(b"\x00" * 32))
        self.expect_error(self.one(rec), "TRUNCATED")

    def test_trailing_insert(self):
        # insert 2 of 4 bytes -> 2 left unused
        ins = b"ABCD"
        rec = simple_rec(op_count=2,
                         ops=bytes([0x01]) + vi(0) + vi(32) + bytes([0x02]) + vi(2),
                         ins_comp=ins, target_len=34,
                         target_crc=crc(BASE[:32] + b"AB"))
        self.expect_error(self.one(rec), "TRAILING_INSERT")

    def test_varint_overlong_6_bytes(self):
        # 0x80 0x80 0x80 0x80 0x80 0x01 -> overlong
        ops = bytes([0x03]) + bytes([0x80, 0x80, 0x80, 0x80, 0x80, 0x01])
        rec = simple_rec(ops=ops, target_len=1, target_crc=0)
        self.expect_error(self.one(rec), "BAD_VARINT")

    def test_varint_redundant_zero(self):
        # value 1 encoded as 0x81 0x00 (non-canonical)
        ops = bytes([0x03, 0x81, 0x00])
        rec = simple_rec(ops=ops, target_len=1, target_crc=crc(b"\x00"))
        self.expect_error(self.one(rec), "BAD_VARINT")

    def test_varint_out_of_range_32bit(self):
        # 5-byte varint whose top nibble sets bit > 32 -> 0xFF 0xFF 0xFF 0xFF 0x10
        ops = bytes([0x03]) + bytes([0xFF, 0xFF, 0xFF, 0xFF, 0x10])
        rec = simple_rec(ops=ops, target_len=1, target_crc=0)
        self.expect_error(self.one(rec), "BAD_VARINT")

    def test_varint_truncated(self):
        # continuation bit set at end of stream
        ops = bytes([0x03, 0x80])
        rec = simple_rec(ops=ops, target_len=1, target_crc=0)
        self.expect_error(self.one(rec), "TRUNCATED")


def lz_patch(ops, comp, raw_len, target_len, target_crc):
    return simple_rec(codec=1, ops=ops, ins_comp=comp, ins_raw_len=raw_len,
                      target_len=target_len, target_crc=target_crc)


class TestLZ77(Base):
    FLAGS = 1

    def wrap(self, rec):
        return hdr(flags=self.FLAGS) + base_block(BASE) + rec

    def test_lz_distance_zero(self):
        # token with dist=0 -> illegal
        # ctrl bit0=1 -> token; token=0 => dist 0, len 3
        comp = bytes([0x01]) + bytes([0x00, 0x00, 0x00])
        rec = lz_patch(bytes([0x01]) + vi(0) + vi(3), comp, 3, 3, crc(b"\x00" * 3))
        self.expect_error(self.wrap(rec), "BAD_LZ")

    def test_lz_distance_over_window(self):
        # dist = 4097 exceeds window. token = (4097<<6)|(len-3)
        dist = 4097
        blen = 3
        tok = (dist << 6) | (blen - 3)
        comp = bytes([0x01]) + struct.pack("<I", tok)[:3]
        rec = lz_patch(bytes([0x01]) + vi(0) + vi(3), comp, 3, 3, crc(b"\x00" * 3))
        self.expect_error(self.wrap(rec), "BAD_LZ")

    def test_lz_backref_before_output(self):
        # dist=1 at start (dp=0) -> illegal
        tok = (1 << 6) | 0
        comp = bytes([0x01]) + struct.pack("<I", tok)[:3]
        rec = lz_patch(bytes([0x01]) + vi(0) + vi(3), comp, 3, 3, crc(b"\x00" * 3))
        self.expect_error(self.wrap(rec), "BAD_LZ")

    def test_lz_overrun_output(self):
        # literal 'A' then backref len 3 but raw_len only 4 -> total would be
        # 1 + 3 = 4 OK; craft len that overshoots: raw_len=3 with ref len 4
        # ctrl bits: bit0 literal, bit1 token
        # literal 'A'
        tok = (1 << 6) | (4 - 3)   # dist 1, len 4
        comp = bytes([0b10]) + b"A" + struct.pack("<I", tok)[:3]
        rec = lz_patch(bytes([0x01]) + vi(0) + vi(3), comp, 3, 3, crc(b"\x00" * 3))
        self.expect_error(self.wrap(rec), "BAD_LZ")

    def test_lz_truncated(self):
        # ctrl says token but only 2 token bytes present
        comp = bytes([0x01, 0x40, 0x00])
        rec = lz_patch(bytes([0x01]) + vi(0) + vi(3), comp, 3, 3, crc(b"\x00" * 3))
        self.expect_error(self.wrap(rec), "BAD_LZ")

    def test_lz_trailing_nonzero_bits(self):
        # raw_len 1, one literal in ctrl byte; remaining 7 bits must be zero,
        # set bit1 -> illegal leftover bits
        comp = bytes([0x02]) + b"A"
        rec = lz_patch(bytes([0x01]) + vi(0) + vi(1), comp, 1, 1, crc(b"\x00"))
        self.expect_error(self.wrap(rec), "BAD_LZ")

    def test_lz_extra_input_bytes(self):
        # complete exactly, then extra trailing byte
        comp = bytes([0x00]) + b"A" + b"EXTRA"
        rec = lz_patch(bytes([0x02]) + vi(1), comp, 1, 1, crc(b"A"))
        self.expect_error(self.wrap(rec), "BAD_LZ")

    def test_lz_literal_ok(self):
        comp = lz_literals(b"HELLO")
        target = b"HELLO"
        rec = lz_patch(bytes([0x02]) + vi(5), comp, 5, 5, crc(target))
        r = self.run_apply(self.wrap(rec))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_lz_backreference_ok(self):
        # bit0 literal 'A', bit1 backref dist=1 len=7 -> "AAAAAAAA"
        tok = (1 << 6) | (7 - 3)
        comp = bytes([0b10]) + b"A" + struct.pack("<I", tok)[:3]
        target = b"A" * 8
        rec = lz_patch(bytes([0x02]) + vi(8), comp, 8, 8, crc(target))
        r = self.run_apply(self.wrap(rec))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = json.loads(r.stdout)
        self.assertEqual(d["total_bytes"], 8)


class TestValidChains(Base):
    """End-to-end correctness: multi-version chains and digests."""

    @staticmethod
    def fnv_digest(images):
        h = 14695981039346656037
        for img in images:
            for b in img:
                h ^= b
                h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
        return "%016x" % h

    def test_three_version_chain(self):
        base = bytes(range(256)) * 4           # 1024 bytes
        # v1: copy base[0:256] + insert 4 + zero 4  -> 264 bytes
        ins1 = b"WXYZ"
        target1 = base[0:256] + ins1 + b"\x00" * 4
        ops1 = bytes([0x01]) + vi(0) + vi(256) + bytes([0x02]) + vi(4) + bytes([0x03]) + vi(4)
        # v2 parent v1: copy v1[0:200] + insert 8 -> 208
        ins2 = b"abcdefgh"
        target2 = target1[0:200] + ins2
        ops2 = bytes([0x01]) + vi(0) + vi(200) + bytes([0x02]) + vi(8)
        # v3 parent v1 (branch): copy v1[100:264] -> 164
        target3 = target1[100:264]
        ops3 = bytes([0x01]) + vi(100) + vi(164)

        rec1 = patch_rec(version_id=10, parent_id=0, op_count=3, ops=ops1,
                         ins_comp=ins1, target_len=len(target1),
                         target_crc=crc(target1))
        rec2 = patch_rec(version_id=20, parent_id=10, op_count=2, ops=ops2,
                         ins_comp=ins2, target_len=len(target2),
                         target_crc=crc(target2))
        rec3 = patch_rec(version_id=30, parent_id=10, op_count=1, ops=ops3,
                         target_len=len(target3), target_crc=crc(target3))

        blob = (hdr(patch_count=3, base_len=len(base),
                    max_target=4096, max_total=1 << 20)
                + base_block(base) + rec1 + rec2 + rec3)
        r = self.run_apply(blob)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = json.loads(r.stdout)
        self.assertTrue(d["ok"])
        self.assertEqual(d["patches"], 3)
        self.assertEqual(d["ops"], 6)
        self.assertEqual(d["total_bytes"], len(target1) + len(target2) + len(target3))
        self.assertEqual(d["digest"], self.fnv_digest([target1, target2, target3]))

    def test_bomb_and_limits_no_false_positive(self):
        # valid compressed insert: 8 raw from 2 comp under 32x limit
        comp = lz_literals(b"12345678")
        target = b"12345678"
        rec = lz_patch(bytes([0x02]) + vi(8), comp, 8, 8, crc(target))
        blob = hdr(flags=1) + base_block(BASE) + rec
        r = self.run_apply(blob)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_truncation_sweep_no_crash(self):
        """Every prefix of a valid archive must be rejected without crashing."""
        # Build a valid 2-patch archive with an LZ77 insert.
        base = bytes(range(200))
        t1 = base[0:100]
        ops1 = bytes([0x01]) + vi(0) + vi(100)
        comp = lz_literals(b"ZZZZ")
        t2 = b"ZZZZ"
        ops2 = bytes([0x02]) + vi(4)
        rec1 = patch_rec(version_id=1, parent_id=0, ops=ops1, target_len=100,
                         target_crc=crc(t1))
        rec2 = patch_rec(codec=1, version_id=2, parent_id=0, ops=ops2,
                         ins_comp=comp, ins_raw_len=4, target_len=4,
                         target_crc=crc(t2))
        blob = (hdr(patch_count=2, base_len=len(base), flags=1)
                + base_block(base) + rec1 + rec2)
        # Sample truncation points (every byte near the boundary + stride).
        points = set(range(0, 64))
        points |= set(range(len(blob) - 80, len(blob)))
        points |= set(range(0, len(blob), 7))
        for n in sorted(points):
            if n >= len(blob):
                continue
            r = self.run_apply(blob[:n])
            self.assertEqual(r.returncode, 1, "truncation at %d not rejected" % n)
            self.assertNotIn("Sanitizer", r.stderr, r.stderr)

    def test_random_mutation_no_crash(self):
        """Random byte mutations must never crash (exit 1 or 0, no sanitizer)."""
        import random
        base = bytes(range(200))
        t1 = base[0:100]
        ops1 = bytes([0x01]) + vi(0) + vi(100)
        comp = lz_literals(b"ZZZZ")
        ops2 = bytes([0x02]) + vi(4)
        rec1 = patch_rec(version_id=1, parent_id=0, ops=ops1, target_len=100,
                         target_crc=crc(t1))
        rec2 = patch_rec(codec=1, version_id=2, parent_id=0, ops=ops2,
                         ins_comp=comp, ins_raw_len=4, target_len=4,
                         target_crc=crc(b"ZZZZ"))
        blob = bytearray(hdr(patch_count=2, base_len=len(base), flags=1)
                         + base_block(base) + rec1 + rec2)
        rng = random.Random(1234)
        for _ in range(200):
            m = bytearray(blob)
            for _ in range(rng.randint(1, 4)):
                pos = rng.randrange(len(m))
                m[pos] = rng.randrange(256)
            r = self.run_apply(bytes(m))
            self.assertIn(r.returncode, (0, 1), r.stdout + r.stderr)
            self.assertNotIn("Sanitizer", r.stderr, r.stderr)


if __name__ == "__main__":
    unittest.main()




