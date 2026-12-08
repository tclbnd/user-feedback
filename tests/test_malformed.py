"""Comprehensive malformed-input suite for binmod (60+ cases).

Runs every case against both the release and the ASan/UBSan binaries.
Each malformed image must be rejected with the mandated error code,
exit status 1, clean JSON on stdout and no sanitizer noise on stderr.
"""
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAGIC = b"BMD2\x7f\x01\r\n"
ERROR_CODES = {
    "BAD_MAGIC", "TRUNCATED", "BAD_HEADER", "BOMB_LIMIT", "BAD_OFFSET",
    "BAD_CRC", "BAD_SECTION", "BAD_WX", "BAD_ALIGN", "BAD_ENTRY",
    "BAD_STRTAB", "BAD_SYMTAB", "BAD_RELOC", "BAD_COMPRESS",
}


def lz_encode_literal(data):
    out = bytearray()
    p = 0
    while p < len(data):
        run = min(128, len(data) - p)
        out.append(run - 1)
        out += data[p:p + run]
        p += run
    return bytes(out)


def lz_encode_overlap(seed, total, dist=64, mlen=130):
    """Deterministic stream using overlapping back-copies."""
    assert len(seed) >= dist and mlen <= 130
    out = bytearray()
    out.append(len(seed) - 1)
    out += seed
    dp = len(seed)
    while dp < total:
        rem = total - dp
        if rem >= mlen:
            out.append(0x80 | (mlen - 3))
            out += struct.pack("<H", dist)
            dp += mlen
        else:
            out.append(rem - 1)
            out += bytes(((dp + k) * 37 + 11) & 0xFF for k in range(rem))
            dp += rem
    return bytes(out)


class Builder:
    """Builds BMD2 images; individual fields can be mutated freely."""

    def __init__(self):
        self.shstr = bytearray(b"\x00.shstrtab\x00.text\x00.strtab\x00.symtab\x00.rela\x00")
        self.text = bytearray(b"\x90" * 32)
        self.strtab = bytearray(b"\x00main\x00helper\x00")
        self.symtab = bytearray(
            struct.pack("<IIII", 1, 1, 0, 16) +
            struct.pack("<IIII", 6, 1, 16, 16))
        self.rela = bytearray(struct.pack("<IIII", 1, 4, 0, 1))
        # (name_off, type, flags, link, data, uncomp_size, align)
        self.secs = [
            (1, 2, 0, 0, self.shstr, None, 8),
            (11, 1, 2, 0, self.text, None, 8),
            (17, 2, 0, 0, self.strtab, None, 8),
            (25, 3, 0, 2, self.symtab, None, 8),
            (33, 4, 0, 3, self.rela, None, 8),
        ]
        self.version = 1
        self.hdr_flags = 0
        self.reserved = 0
        self.entry_sec = 1
        self.entry_off = 0
        # Optional raw override of header fields / sh table.
        self.sec_count_override = None
        self.shstr_idx = 0
        self.sh_off_override = None
        self.sh_crc_bad = False
        self.hdr_corruptor = None
        self.sh_corruptor = None
        self.sec_corruptors = {}
        self.extra_tail = b""

    def add_section(self, stype, flags, data, link=0, align=8, name=None,
                    uncomp=None):
        noff = len(self.shstr)
        nm = name or (".s%d" % len(self.secs))
        self.shstr += nm.encode() + b"\x00"
        idx = len(self.secs)
        self.secs.append((noff, stype, flags, link, bytearray(data), uncomp, align))
        return idx

    def build(self):
        body = bytearray(40)
        sh = bytearray()
        records = []
        for (noff, stype, flags, link, data, uncomp, align) in self.secs:
            while len(body) % align:
                body.append(0)
            foff = len(body)
            payload = bytes(data)
            body += payload
            ulen = uncomp if uncomp is not None else len(payload)
            rec = struct.pack("<IIIIQIIII", noff, stype, flags, link, foff,
                              len(payload), ulen, align,
                              zlib.crc32(payload) & 0xFFFFFFFF)
            records.append(bytearray(rec))
            sh += rec
        while len(body) % 8:
            body.append(0)
        sh_off = self.sh_off_override if self.sh_off_override is not None else len(body)
        sec_count = self.sec_count_override if self.sec_count_override is not None else len(self.secs)
        for idx, mut in self.sec_corruptors.items():
            mut(records[idx], body)
        sh = bytearray()
        for rec in records:
            sh += rec
        if self.sh_corruptor is not None:
            self.sh_corruptor(sh, body)
        sh_crc = zlib.crc32(sh) & 0xFFFFFFFF
        if self.sh_crc_bad:
            sh_crc ^= 0xDEADBEEF
        body += sh + struct.pack("<I", sh_crc)
        body += self.extra_tail
        hdr = struct.pack("<8sHHIIIQII", MAGIC, self.version, self.hdr_flags,
                          sec_count, self.shstr_idx, self.reserved,
                          sh_off, self.entry_sec, self.entry_off)
        body[:40] = hdr
        if self.hdr_corruptor is not None:
            self.hdr_corruptor(body)
        return bytes(body)


def run_case(binary, blob):
    with tempfile.NamedTemporaryFile(suffix=".bmd", dir=os.environ["TEST_TMP"],
                                     delete=False) as tf:
        tf.write(blob)
        path = tf.name
    try:
        p = subprocess.run([str(binary), "inspect", path],
                           capture_output=True, text=True, timeout=30)
        return p
    finally:
        os.unlink(path)


class MalformedTests(unittest.TestCase):
    binaries = [ROOT / "binmod", ROOT / "binmod_asan"]

    def assertRejected(self, blob, expected):
        self.assertIn(expected, ERROR_CODES)
        for binary in self.binaries:
            if not binary.exists():
                self.skipTest("%s missing" % binary)
            p = run_case(binary, blob)
            self.assertEqual(p.returncode, 1,
                             "%s accepted invalid input (%s): %s | %s"
                             % (binary.name, expected, p.stdout, p.stderr))
            try:
                j = json.loads(p.stdout)
            except json.JSONDecodeError:
                self.fail("%s emitted non-JSON output: %r" % (binary.name, p.stdout))
            self.assertFalse(j["ok"])
            self.assertEqual(j["error"], expected,
                             "%s: want %s got %s" % (binary.name, expected, j["error"]))
            self.assertNotIn("ERROR: ", p.stderr, p.stderr)
            self.assertNotIn("runtime error", p.stderr, p.stderr)
            self.assertNotIn("AddressSanitizer", p.stderr, p.stderr)
            self.assertNotIn("UndefinedBehaviorSanitizer", p.stderr, p.stderr)

    def assertAccepted(self, blob):
        for binary in self.binaries:
            if not binary.exists():
                self.skipTest("%s missing" % binary)
            p = run_case(binary, blob)
            self.assertEqual(p.returncode, 0,
                             "%s rejected valid input: %s | %s"
                             % (binary.name, p.stdout, p.stderr))
            j = json.loads(p.stdout)
            self.assertTrue(j["ok"], p.stdout)
        return json.loads(run_case(self.binaries[0], blob).stdout)

    # ---- valid baseline / digest properties --------------------------

    def test_00_baseline_valid(self):
        self.assertAccepted(Builder().build())

    def test_01_digest_stable(self):
        blob = Builder().build()
        a = self.assertAccepted(blob)
        b = self.assertAccepted(blob)
        self.assertEqual(a["digest"], b["digest"])

    def test_02_compressed_valid_with_overlap(self):
        b = Builder()
        total = 4096
        comp = lz_encode_overlap(b"\x41" * 128, total)
        idx = b.add_section(1, 0x01 | 0x02, comp, align=8, name=".lz",
                            uncomp=total)
        b.entry_sec = idx
        j = self.assertAccepted(b.build())
        self.assertEqual(j["sections"], 6)

    def test_03_compressed_and_uncompressed_digest_equal(self):
        # Same expanded bytes via two encodings must yield the same digest.
        payload = bytes((i * 131 + 7) & 0xFF for i in range(2048))
        b1 = Builder()
        i1 = b1.add_section(1, 0x02, payload, name=".same", align=8)
        b1.entry_sec = i1
        j1 = self.assertAccepted(b1.build())
        b2 = Builder()
        i2 = b2.add_section(1, 0x01 | 0x02, lz_encode_literal(payload),
                            name=".same", align=8, uncomp=len(payload))
        b2.entry_sec = i2
        j2 = self.assertAccepted(b2.build())
        self.assertEqual(j1["digest"], j2["digest"])

    # ---- BAD_MAGIC / TRUNCATED / BAD_HEADER ---------------------------

    def test_10_bad_magic_short(self):
        self.assertRejected(b"NOPE0000", "BAD_MAGIC")

    def test_11_bad_magic_full_header(self):
        b = Builder()
        b.hdr_corruptor = lambda buf: buf.__setitem__(0, ord("X"))
        self.assertRejected(b.build(), "BAD_MAGIC")

    def test_12_truncated_three_bytes(self):
        self.assertRejected(b"BMD", "BAD_MAGIC")

    def test_13_truncated_magic_then_cut(self):
        blob = Builder().build()
        self.assertRejected(MAGIC + b"\x01\x02", "TRUNCATED")

    def test_14_truncated_header_only(self):
        self.assertRejected(MAGIC + b"\x00" * 20, "TRUNCATED")

    def test_15_bad_version(self):
        b = Builder(); b.version = 2
        self.assertRejected(b.build(), "BAD_HEADER")

    def test_16_bad_hdr_flags(self):
        b = Builder(); b.hdr_flags = 0x0001
        self.assertRejected(b.build(), "BAD_HEADER")

    def test_17_bad_reserved(self):
        b = Builder(); b.reserved = 9
        self.assertRejected(b.build(), "BAD_HEADER")

    def test_18_zero_sections(self):
        b = Builder(); b.sec_count_override = 0
        self.assertRejected(b.build(), "BAD_HEADER")

    def test_19_shstr_idx_oob(self):
        b = Builder(); b.shstr_idx = 99
        self.assertRejected(b.build(), "BAD_HEADER")

    def test_19b_entry_sec_oob(self):
        b = Builder(); b.entry_sec = 99
        self.assertRejected(b.build(), "BAD_HEADER")

    def test_19c_bomb_section_count(self):
        b = Builder(); b.sec_count_override = 1025
        self.assertRejected(b.build(), "BOMB_LIMIT")

    # ---- BAD_OFFSET ---------------------------------------------------

    def test_20_shtable_past_eof(self):
        b = Builder()
        b.sh_off_override = 0xFFFFFFFFFFFF0000
        self.assertRejected(b.build(), "BAD_OFFSET")

    def test_21_shtable_inside_header(self):
        b = Builder()
        b.sh_off_override = 16
        self.assertRejected(b.build(), "BAD_OFFSET")

    def test_22_section_data_past_eof(self):
        b = Builder()
        def mut(rec, body):
            target = (len(body) + 512) & ~7  # aligned, strictly beyond EOF
            struct.pack_into("<Q", rec, 16, target)
        b.sec_corruptors[0] = mut
        self.assertRejected(b.build(), "BAD_OFFSET")

    def test_23_section_data_inside_header(self):
        b = Builder()
        b.sec_corruptors[1] = lambda rec, body: struct.pack_into("<Q", rec, 16, 8)
        self.assertRejected(b.build(), "BAD_OFFSET")

    def test_24_overlapping_sections(self):
        # Point section 2 at section 1's data start.
        b2 = Builder()
        first_off = {}
        def grab(rec, body):
            first_off["v"] = struct.unpack_from("<Q", rec, 16)[0]
        b2.sec_corruptors[1] = grab
        b2.build()  # populate first_off
        def force(rec, body):
            struct.pack_into("<Q", rec, 16, first_off["v"])
        b2.sec_corruptors[2] = force
        self.assertRejected(b2.build(), "BAD_OFFSET")

    def test_25_section_overlaps_shtable(self):
        b = Builder()
        def mut(rec, body):
            # sh starts right after body; point data at body end.
            struct.pack_into("<Q", rec, 16, len(body) - 8)
        b.sec_corruptors[4] = mut
        self.assertRejected(b.build(), "BAD_OFFSET")

    def test_26_huge_file_size_overflow(self):
        b = Builder()
        # Compressed PROGBITS: file_size may exceed uncomp_size; an
        # enormous file_size then overflows the file bounds.
        def mut(rec, body):
            struct.pack_into("<I", rec, 8, 0x01 | 0x02)
            struct.pack_into("<I", rec, 24, 0xFFFFFFFF)
        b.sec_corruptors[1] = mut
        self.assertRejected(b.build(), "BAD_OFFSET")

    # ---- BAD_CRC ------------------------------------------------------

    def test_30_bad_shtable_crc(self):
        b = Builder(); b.sh_crc_bad = True
        self.assertRejected(b.build(), "BAD_CRC")

    def test_31_bad_section_crc(self):
        b = Builder()
        b.sec_corruptors[1] = lambda rec, body: struct.pack_into("<I", rec, 36, 0x12345678)
        self.assertRejected(b.build(), "BAD_CRC")

    def test_32_bad_strtab_crc(self):
        b = Builder()
        b.sec_corruptors[2] = lambda rec, body: struct.pack_into("<I", rec, 36, 0x11111111)
        self.assertRejected(b.build(), "BAD_CRC")

    def test_33_bad_symtab_crc(self):
        b = Builder()
        b.sec_corruptors[3] = lambda rec, body: struct.pack_into("<I", rec, 36, 0x22222222)
        self.assertRejected(b.build(), "BAD_CRC")

    def test_34_bad_rela_crc(self):
        b = Builder()
        b.sec_corruptors[4] = lambda rec, body: struct.pack_into("<I", rec, 36, 0x33333333)
        self.assertRejected(b.build(), "BAD_CRC")

    def test_35_bad_compressed_crc(self):
        b = Builder()
        comp = lz_encode_literal(b"\x55" * 256)
        idx = b.add_section(1, 0x01 | 0x02, comp, name=".c", uncomp=256)
        def mut(rec, body):
            struct.pack_into("<I", rec, 36, 0xABCDABCD)
        b.sec_corruptors[idx] = mut
        self.assertRejected(b.build(), "BAD_CRC")

    # ---- BAD_SECTION / BAD_WX / BAD_ALIGN / BOMB_LIMIT ----------------

    def test_40_bad_section_type(self):
        b = Builder()
        b.sec_corruptors[1] = lambda rec, body: struct.pack_into("<I", rec, 4, 99)
        self.assertRejected(b.build(), "BAD_SECTION")

    def test_41_unknown_flag(self):
        b = Builder()
        b.sec_corruptors[1] = lambda rec, body: struct.pack_into("<I", rec, 8, 0x80000000)
        self.assertRejected(b.build(), "BAD_SECTION")

    def test_42_wx_conflict(self):
        b = Builder()
        b.sec_corruptors[1] = lambda rec, body: struct.pack_into("<I", rec, 8, 0x06)
        self.assertRejected(b.build(), "BAD_WX")

    def test_43_compressed_strtab_rejected(self):
        b = Builder()
        b.sec_corruptors[2] = lambda rec, body: struct.pack_into("<I", rec, 8, 0x01)
        self.assertRejected(b.build(), "BAD_SECTION")

    def test_44_uncomp_size_mismatch(self):
        b = Builder()
        b.sec_corruptors[1] = lambda rec, body: struct.pack_into("<I", rec, 28, 33)
        self.assertRejected(b.build(), "BAD_SECTION")

    def test_45_align_not_power_of_two(self):
        b = Builder()
        b.sec_corruptors[1] = lambda rec, body: struct.pack_into("<I", rec, 32, 12)
        self.assertRejected(b.build(), "BAD_ALIGN")

    def test_46_align_zero(self):
        b = Builder()
        b.sec_corruptors[1] = lambda rec, body: struct.pack_into("<I", rec, 32, 0)
        self.assertRejected(b.build(), "BAD_ALIGN")

    def test_47_align_too_large(self):
        b = Builder()
        b.sec_corruptors[1] = lambda rec, body: struct.pack_into("<I", rec, 32, 8192)
        self.assertRejected(b.build(), "BAD_ALIGN")

    def test_48_unaligned_file_off(self):
        b = Builder()
        b.sec_corruptors[1] = lambda rec, body: struct.pack_into("<Q", rec, 16, 41)
        self.assertRejected(b.build(), "BAD_ALIGN")

    def test_49_single_section_bomb(self):
        b = Builder()
        big = 17 * 1024 * 1024
        def mut(rec, body):
            struct.pack_into("<I", rec, 24, big)
            struct.pack_into("<I", rec, 28, big)
        b.sec_corruptors[0] = mut
        self.assertRejected(b.build(), "BOMB_LIMIT")

    def test_49b_total_bomb(self):
        b = Builder()
        big = 16 * 1024 * 1024
        # Keep file_size == uncomp_size so the descriptor consistency
        # check passes; the aggregate 80 MiB trips the total bomb limit.
        for i in range(len(b.secs)):
            b.sec_corruptors[i] = (lambda v:
                lambda rec, body: (struct.pack_into("<I", rec, 24, v),
                                   struct.pack_into("<I", rec, 28, v)))(big)
        self.assertRejected(b.build(), "BOMB_LIMIT")

    # ---- BAD_ENTRY ----------------------------------------------------

    def test_50_entry_into_non_exec(self):
        b = Builder()
        b.sec_corruptors[1] = lambda rec, body: struct.pack_into("<I", rec, 8, 0x00)
        self.assertRejected(b.build(), "BAD_ENTRY")

    def test_51_entry_into_strtab(self):
        b = Builder(); b.entry_sec = 0
        self.assertRejected(b.build(), "BAD_ENTRY")

    def test_52_entry_off_out_of_range(self):
        b = Builder(); b.entry_off = 32
        self.assertRejected(b.build(), "BAD_ENTRY")

    # ---- BAD_STRTAB ---------------------------------------------------

    def test_60_strtab_too_short(self):
        b = Builder()
        idx = b.add_section(2, 0, b"\x00", name=".st1")
        self.assertRejected(b.build(), "BAD_STRTAB")

    def test_61_strtab_bad_first_byte(self):
        b = Builder()
        idx = b.add_section(2, 0, b"a\x00", name=".st2")
        self.assertRejected(b.build(), "BAD_STRTAB")

    def test_62_strtab_bad_last_byte(self):
        b = Builder()
        idx = b.add_section(2, 0, b"\x00ab", name=".st3")
        self.assertRejected(b.build(), "BAD_STRTAB")

    def test_63_shstr_idx_not_strtab(self):
        b = Builder(); b.shstr_idx = 1  # .text is PROGBITS
        self.assertRejected(b.build(), "BAD_HEADER")

    def test_64_bad_section_name_offset(self):
        b = Builder()
        b.sec_corruptors[1] = lambda rec, body: struct.pack_into("<I", rec, 0, 9999)
        self.assertRejected(b.build(), "BAD_STRTAB")

    def test_65_zero_name_offset(self):
        b = Builder()
        b.sec_corruptors[1] = lambda rec, body: struct.pack_into("<I", rec, 0, 0)
        self.assertRejected(b.build(), "BAD_STRTAB")

    def test_66_name_unterminated(self):
        b = Builder()
        # Point name at the last NUL so no terminator exists after it.
        b.sec_corruptors[1] = lambda rec, body: struct.pack_into("<I", rec, 0, len(bytes(b.shstr)) - 1)
        self.assertRejected(b.build(), "BAD_STRTAB")

    def test_67_name_illegal_char(self):
        b = Builder()
        # Patch the actual string bytes in shstr then fix CRC automatically
        # via rebuild: mutate body data through sh_corruptor is hard, so
        # alter the bytearray content before build.
        b.shstr[2] = 0x01
        self.assertRejected(b.build(), "BAD_STRTAB")

    # ---- BAD_SYMTAB ---------------------------------------------------

    def test_70_symtab_bad_size(self):
        b = Builder()
        idx = b.add_section(3, 0, b"\x00" * 15, link=2, name=".sy1")
        self.assertRejected(b.build(), "BAD_SYMTAB")

    def test_71_symtab_link_not_strtab(self):
        b = Builder()
        b.sec_corruptors[3] = lambda rec, body: struct.pack_into("<I", rec, 12, 1)
        self.assertRejected(b.build(), "BAD_SYMTAB")

    def test_72_sym_name_bad(self):
        b = Builder()
        b.symtab[0:4] = struct.pack("<I", 9999)
        self.assertRejected(b.build(), "BAD_SYMTAB")

    def test_73_sym_target_not_progbits(self):
        b = Builder()
        b.symtab[4:8] = struct.pack("<I", 2)  # strtab section
        self.assertRejected(b.build(), "BAD_SYMTAB")

    def test_74_sym_target_oob(self):
        b = Builder()
        b.symtab[4:8] = struct.pack("<I", 42)
        self.assertRejected(b.build(), "BAD_SYMTAB")

    def test_75_sym_span_overflow(self):
        b = Builder()
        b.symtab[8:16] = struct.pack("<II", 30, 10)
        self.assertRejected(b.build(), "BAD_SYMTAB")

    def test_76_sym_name_zero(self):
        b = Builder()
        b.symtab[0:4] = struct.pack("<I", 0)
        self.assertRejected(b.build(), "BAD_SYMTAB")

    # ---- BAD_RELOC ----------------------------------------------------

    def test_80_rela_bad_size(self):
        b = Builder()
        b.add_section(4, 0, b"\x00" * 9, link=3, name=".r1")
        self.assertRejected(b.build(), "BAD_RELOC")

    def test_81_rela_link_not_symtab(self):
        b = Builder()
        b.sec_corruptors[4] = lambda rec, body: struct.pack_into("<I", rec, 12, 2)
        self.assertRejected(b.build(), "BAD_RELOC")

    def test_82_rela_bad_rtype(self):
        b = Builder()
        b.rela[12:16] = struct.pack("<I", 7)
        self.assertRejected(b.build(), "BAD_RELOC")

    def test_83_rela_sym_oob(self):
        b = Builder()
        b.rela[8:12] = struct.pack("<I", 55)
        self.assertRejected(b.build(), "BAD_RELOC")

    def test_84_rela_target_not_progbits(self):
        b = Builder()
        b.rela[0:4] = struct.pack("<I", 2)
        self.assertRejected(b.build(), "BAD_RELOC")

    def test_85_rela_8byte_span_overflow(self):
        b = Builder()
        b.rela[4:8] = struct.pack("<I", 28)
        b.rela[12:16] = struct.pack("<I", 2)
        self.assertRejected(b.build(), "BAD_RELOC")

    def test_86_rela_4byte_span_overflow(self):
        b = Builder()
        b.rela[4:8] = struct.pack("<I", 30)
        self.assertRejected(b.build(), "BAD_RELOC")

    def test_87_rela_target_sec_oob(self):
        b = Builder()
        b.rela[0:4] = struct.pack("<I", 200)
        self.assertRejected(b.build(), "BAD_RELOC")

    # ---- BAD_COMPRESS / TRUNCATED (compressed) ------------------------

    def test_90_compress_dist_zero(self):
        b = Builder()
        stream = bytes([0x80]) + struct.pack("<H", 0)
        idx = b.add_section(1, 0x01 | 0x02, stream, name=".z0", uncomp=16)
        self.assertRejected(b.build(), "BAD_COMPRESS")

    def test_91_compress_dist_too_big(self):
        b = Builder()
        stream = bytes([0x80]) + struct.pack("<H", 1000)
        idx = b.add_section(1, 0x01 | 0x02, stream, name=".z1", uncomp=16)
        self.assertRejected(b.build(), "BAD_COMPRESS")

    def test_92_compress_output_overrun(self):
        b = Builder()
        # match claims 130 bytes but uncomp_size is only 16
        seed = bytes([127]) + b"\x42" * 128
        stream = seed + bytes([0xFF]) + struct.pack("<H", 64)
        idx = b.add_section(1, 0x01 | 0x02, stream, name=".z2", uncomp=16)
        self.assertRejected(b.build(), "BAD_COMPRESS")

    def test_93_compress_trailing_bytes(self):
        b = Builder()
        good = lz_encode_literal(b"\x61" * 64)
        idx = b.add_section(1, 0x01 | 0x02, good + b"\x00", name=".z3", uncomp=64)
        self.assertRejected(b.build(), "BAD_COMPRESS")

    def test_94_compress_truncated_literal(self):
        b = Builder()
        stream = bytes([10]) + b"\x01\x02"  # promises 11, gives 2
        idx = b.add_section(1, 0x01 | 0x02, stream, name=".z4", uncomp=11)
        self.assertRejected(b.build(), "TRUNCATED")

    def test_95_compress_truncated_match_dist(self):
        b = Builder()
        seed = bytes([127]) + b"\x43" * 128
        stream = seed + bytes([0x80, 0x40])  # missing second dist byte
        idx = b.add_section(1, 0x01 | 0x02, stream, name=".z5", uncomp=128 + 3)
        self.assertRejected(b.build(), "TRUNCATED")

    def test_96_compress_truncated_control(self):
        b = Builder()
        stream = lz_encode_literal(b"\x09" * 32)
        idx = b.add_section(1, 0x01 | 0x02, stream[:-1], name=".z6", uncomp=32)
        self.assertRejected(b.build(), "TRUNCATED")

    def test_97_compress_overlap_valid(self):
        b = Builder()
        stream = lz_encode_overlap(b"\x77" * 128, 1024, dist=64, mlen=130)
        idx = b.add_section(1, 0x01 | 0x02, stream, name=".z7", uncomp=1024)
        self.assertAccepted(b.build())

    def test_98_compress_ring_wrap_valid(self):
        # Output exceeds the 64 KiB ring with in-window distances, so
        # back-references must resolve through ring-index wrapping.
        b = Builder()
        total = 200000
        dist, mlen = 40000, 130
        # Seed a window large enough for the first back-reference.
        seed = bytes((i * 7 + 3) & 0xFF for i in range(dist))
        out = bytearray()
        p = 0
        while p < len(seed):
            run = min(128, len(seed) - p)
            out.append(run - 1)
            out += seed[p:p + run]
            p += run
        dp = len(seed)
        while dp < total:
            rem = total - dp
            if rem >= mlen:
                out.append(0x80 | (mlen - 3))
                out += struct.pack("<H", dist)
                dp += mlen
            else:
                out.append(rem - 1)
                out += bytes(((dp + k) * 37 + 11) & 0xFF for k in range(rem))
                dp += rem
        idx = b.add_section(1, 0x01 | 0x02, bytes(out), name=".z8", uncomp=total)
        self.assertAccepted(b.build())

    def test_99_compressed_note_valid(self):
        b = Builder()
        payload = b"NOTE-" * 100
        idx = b.add_section(5, 0x01, lz_encode_literal(payload),
                            name=".nz", uncomp=len(payload))
        self.assertAccepted(b.build())


if __name__ == "__main__":
    os.makedirs(os.environ["TEST_TMP"], exist_ok=True)
    unittest.main(verbosity=2)

