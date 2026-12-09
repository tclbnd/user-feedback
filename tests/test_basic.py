import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

BIN = Path("./ebpfchk").resolve()


def make_sec(stype, codec, name, raw, comp=None, sec_id=0):
    if comp is None:
        comp = raw
    nb = name.encode("ascii")
    crc = zlib.crc32(raw) & 0xFFFFFFFF
    return struct.pack("<BBHHIIII", stype, codec, 0, len(nb), len(raw), len(comp), crc, sec_id) + nb + comp


def insn(op, dst=0, src=0, off=0, imm=0):
    return struct.pack("<BBhi", op, (dst & 0xF) | ((src & 0xF) << 4), off, imm)


class TestBasic(unittest.TestCase):
    def test_valid_prog_and_map(self):
        mdef = struct.pack("<IIII", 2, 4, 8, 4)
        zdat = struct.pack("<I", 2) + struct.pack("<I", 0) + b"12345678" + struct.pack("<I", 1) + b"abcdefgh"
        prog = insn(0xB7, dst=0, imm=7) + insn(0x95)
        blob = b"EBPF01\x00\x00" + struct.pack("<II", 3, 0) + make_sec(2, 0, "m1", mdef, sec_id=1) + make_sec(3, 0, "d1", zdat, sec_id=1) + make_sec(1, 0, "p1", prog, sec_id=0)
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "ok.ebpf"
            fp.write_bytes(blob)
            r = subprocess.run([str(BIN), "verify", str(fp)], capture_output=True, text=True, check=False)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            d = json.loads(r.stdout.strip())
            self.assertTrue(d["ok"])
            self.assertEqual(d["sections"], 3)
            self.assertEqual(d["progs"], 1)
            self.assertEqual(d["maps"], 1)
            self.assertEqual(d["insns"], 2)

    def test_bad_magic_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "bad.ebpf"
            fp.write_bytes(b"NOPE01\x00\x00" + struct.pack("<II", 1, 0))
            r = subprocess.run([str(BIN), "verify", str(fp)], capture_output=True, text=True, check=False)
            self.assertEqual(r.returncode, 1)
            d = json.loads(r.stdout.strip())
            self.assertEqual(d["error"], "BAD_HEADER")


GOOD_PROG = insn(0xB7, dst=0, imm=7) + insn(0x95)
MDEF = struct.pack("<IIII", 2, 4, 8, 4)
ZDAT = struct.pack("<I", 2) + struct.pack("<I", 0) + b"12345678" + struct.pack("<I", 1) + b"abcdefgh"


def sec(stype, codec, name, raw, comp=None, sec_id=0, reserved=0, crc=None, raw_len=None, comp_len=None):
    if comp is None:
        comp = raw
    nb = name.encode("ascii") if isinstance(name, str) else name
    rl = len(raw) if raw_len is None else raw_len
    cl = len(comp) if comp_len is None else comp_len
    c = (zlib.crc32(raw) & 0xFFFFFFFF) if crc is None else crc
    return struct.pack("<BBHHIIII", stype, codec, reserved, len(nb), rl, cl, c, sec_id) + nb + comp


def blob(*secs, flags=0, magic=b"EBPF01\x00\x00", cnt=None, tail=b""):
    c = len(secs) if cnt is None else cnt
    return magic + struct.pack("<II", c, flags) + b"".join(secs) + tail


def okfile():
    return blob(sec(2, 0, "m1", MDEF, sec_id=1), sec(3, 0, "d1", ZDAT, sec_id=1), sec(1, 0, "p1", GOOD_PROG))


def pw(*ins):
    return blob(sec(1, 0, "p", b"".join(ins)))


LZ_MD = sec(2, 0, "m", struct.pack("<IIII", 2, 4, 4, 4), sec_id=1)
PROGS = sec(1, 0, "p", GOOD_PROG)


def lzsec(comp, raw_len, name="d", sec_id=1):
    return sec(3, 1, name, b"", comp=comp, sec_id=sec_id, raw_len=raw_len, crc=0)


CASES = [
    ("valid", okfile(), None),
    ("short-file", b"EBPF01", "TRUNCATED"),
    ("bad-magic", blob(sec(1, 0, "p", GOOD_PROG), magic=b"NOPE01\0\0"), "BAD_HEADER"),
    ("cnt-0", blob(cnt=0), "BAD_HEADER"),
    ("cnt-1025", blob(cnt=1025), "BAD_HEADER"),
    ("flags", blob(sec(1, 0, "p", GOOD_PROG), flags=1), "BAD_HEADER"),
    ("no-prog", blob(sec(2, 0, "m1", MDEF, sec_id=1)), "BAD_HEADER"),
    ("trailing", blob(sec(1, 0, "p", GOOD_PROG), tail=b"X"), "TRAILING_DATA"),
    ("trunc-sechdr", b"EBPF01\0\0" + struct.pack("<II", 1, 0) + b"\x01\x00", "TRUNCATED"),
    ("bad-stype", blob(sec(9, 0, "x", b"zz"), sec(1, 0, "p", GOOD_PROG)), "BAD_SECTION"),
    ("codec-2", blob(sec(1, 2, "p", GOOD_PROG)), "BAD_CODEC"),
    ("codec-lz-on-prog", blob(sec(1, 1, "p", GOOD_PROG)), "BAD_CODEC"),
    ("reserved", blob(sec(1, 0, "p", GOOD_PROG, reserved=1)), "BAD_SECTION"),
    ("name-empty", blob(sec(1, 0, "", GOOD_PROG)), "BAD_NAME"),
    ("name-long", blob(sec(1, 0, "a" * 65, GOOD_PROG)), "BAD_NAME"),
    ("name-badchar", blob(sec(1, 0, "a b", GOOD_PROG)), "BAD_NAME"),
    ("name-dotdot", blob(sec(1, 0, "a..b", GOOD_PROG)), "BAD_NAME"),
    ("name-dup", blob(sec(2, 0, "m1", MDEF, sec_id=1), sec(1, 0, "m1", GOOD_PROG)), "DUP_SECTION"),
    ("raw-ne-comp-raw-codec", blob(sec(1, 0, "p", GOOD_PROG, comp_len=8)), "BAD_SECTION"),
    ("prog-secid", blob(sec(1, 0, "p", GOOD_PROG, sec_id=3)), "BAD_SECTION"),
    ("comp-beyond-file", blob(sec(1, 0, "p", GOOD_PROG))[:-4], "TRUNCATED"),
    ("comp-len-huge-lz", blob(LZ_MD, sec(3, 1, "d", b"", comp=bytes([0x03]) + b"abcd", sec_id=1, raw_len=12, comp_len=10 ** 6, crc=0), PROGS), "TRUNCATED"),
    ("crc", blob(sec(1, 0, "p", GOOD_PROG, crc=0xDEADBEEF)), "CRC_MISMATCH"),
    ("mapdef-id-0", blob(sec(2, 0, "m", MDEF, sec_id=0), PROGS), "BAD_MAP"),
    ("mapdef-id-big", blob(sec(2, 0, "m", MDEF, sec_id=65536), PROGS), "BAD_MAP"),
    ("mapdef-id-dup", blob(sec(2, 0, "m", MDEF, sec_id=1), sec(2, 0, "n", MDEF, sec_id=1), PROGS), "BAD_MAP"),
    ("mapdef-len", blob(sec(2, 0, "m", MDEF + b"X", sec_id=1), PROGS), "BAD_MAP"),
    ("mapdef-type", blob(sec(2, 0, "m", struct.pack("<IIII", 3, 4, 8, 4), sec_id=1), PROGS), "BAD_MAP"),
    ("mapdef-ksz0", blob(sec(2, 0, "m", struct.pack("<IIII", 1, 0, 8, 4), sec_id=1), PROGS), "BAD_MAP"),
    ("mapdef-ksz257", blob(sec(2, 0, "m", struct.pack("<IIII", 1, 257, 8, 4), sec_id=1), PROGS), "BAD_MAP"),
    ("mapdef-array-ksz", blob(sec(2, 0, "m", struct.pack("<IIII", 2, 8, 8, 4), sec_id=1), PROGS), "BAD_MAP"),
    ("mapdef-vsz0", blob(sec(2, 0, "m", struct.pack("<IIII", 1, 4, 0, 4), sec_id=1), PROGS), "BAD_MAP"),
    ("mapdef-vsz-big", blob(sec(2, 0, "m", struct.pack("<IIII", 1, 4, 4097, 4), sec_id=1), PROGS), "BAD_MAP"),
    ("mapdef-maxent0", blob(sec(2, 0, "m", struct.pack("<IIII", 1, 4, 8, 0), sec_id=1), PROGS), "BAD_MAP"),
    ("mapdef-maxent-big", blob(sec(2, 0, "m", struct.pack("<IIII", 1, 4, 8, 65537), sec_id=1), PROGS), "BAD_MAP"),
    ("mapdef-mem", blob(sec(2, 0, "m", struct.pack("<IIII", 1, 256, 4096, 65536), sec_id=1), PROGS), "BAD_MAP"),
    ("zmap-fwd-ref", blob(sec(3, 0, "d", ZDAT, sec_id=1), sec(2, 0, "m", MDEF, sec_id=1), PROGS), "BAD_MAP"),
    ("zmap-unknown", blob(sec(3, 0, "d", ZDAT, sec_id=7), PROGS), "BAD_MAP"),
    ("zmap-double-init", blob(sec(2, 0, "m", MDEF, sec_id=1), sec(3, 0, "d", ZDAT, sec_id=1), sec(3, 0, "e", ZDAT, sec_id=1), PROGS), "BAD_MAP"),
    ("zmap-short", blob(sec(2, 0, "m", MDEF, sec_id=1), sec(3, 0, "d", b"\x01\x00", sec_id=1), PROGS), "BAD_MAP"),
    ("zmap-cnt-over", blob(sec(2, 0, "m", MDEF, sec_id=1), sec(3, 0, "d", struct.pack("<I", 5) + b"\x00" * 60, sec_id=1), PROGS), "BAD_MAP"),
    ("zmap-len-mismatch", blob(sec(2, 0, "m", MDEF, sec_id=1), sec(3, 0, "d", ZDAT + b"X", sec_id=1), PROGS), "BAD_MAP"),
    ("zmap-dup-key", blob(sec(2, 0, "m", MDEF, sec_id=1),
                          sec(3, 0, "d", struct.pack("<I", 2) + struct.pack("<I", 1) + b"12345678" + struct.pack("<I", 1) + b"abcdefgh", sec_id=1),
                          PROGS), "BAD_MAP"),
    ("zmap-array-oob-key", blob(sec(2, 0, "m", MDEF, sec_id=1),
                                sec(3, 0, "d", struct.pack("<I", 1) + struct.pack("<I", 4) + b"12345678", sec_id=1),
                                PROGS), "BAD_MAP"),
    ("prog-empty", blob(sec(1, 0, "p", b"")), "BAD_INSN"),
    ("prog-misaligned", blob(sec(1, 0, "p", GOOD_PROG + b"\x95")), "BAD_INSN"),
    ("bad-opcode", pw(insn(0x00), insn(0x95)), "BAD_INSN"),
    ("alu-imm-dst10", pw(insn(0xB7, dst=10), insn(0x95)), "BAD_REG"),
    ("alu-imm-dst11", pw(insn(0xB7, dst=11), insn(0x95)), "BAD_REG"),
    ("alu-imm-src", pw(insn(0xB7, src=1), insn(0x95)), "BAD_INSN"),
    ("alu-imm-off", pw(insn(0xB7, off=1), insn(0x95)), "BAD_INSN"),
    ("div-zero", pw(insn(0x37, dst=1, imm=0), insn(0x95)), "DIV_BY_ZERO"),
    ("mod-zero", pw(insn(0x97, dst=1, imm=0), insn(0x95)), "DIV_BY_ZERO"),
    ("lsh-64", pw(insn(0x67, dst=1, imm=64), insn(0x95)), "BAD_INSN"),
    ("rsh-neg", pw(insn(0x77, dst=1, imm=-1), insn(0x95)), "BAD_INSN"),
    ("alu-reg-src11", pw(insn(0x0F, dst=1, src=11), insn(0x95)), "BAD_REG"),
    ("alu-reg-dst10", pw(insn(0x0F, dst=10, src=1), insn(0x95)), "BAD_REG"),
    ("alu-reg-imm", pw(insn(0x0F, dst=1, src=1, imm=1), insn(0x95)), "BAD_INSN"),
    ("ldx-dst10", pw(insn(0x79, dst=10, src=1, off=0), insn(0x95)), "BAD_REG"),
    ("ldx-imm", pw(insn(0x79, dst=1, src=1, imm=1), insn(0x95)), "BAD_INSN"),
    ("ldx-stack-oob", pw(insn(0x79, dst=1, src=10, off=-520), insn(0x95)), "BAD_STACK"),
    ("ldx-stack-pos", pw(insn(0x79, dst=1, src=10, off=0), insn(0x95)), "BAD_STACK"),
    ("ldx-stack-align", pw(insn(0x79, dst=1, src=10, off=-12), insn(0x95)), "BAD_STACK"),
    ("ldx32-stack-ok", pw(insn(0x61, dst=1, src=10, off=-4), insn(0x95)), None),
    ("ldx32-stack-align", pw(insn(0x61, dst=1, src=10, off=-6), insn(0x95)), "BAD_STACK"),
    ("stx-base-fp-ok", pw(insn(0x7B, dst=10, src=1, off=-8), insn(0x95)), None),
    ("stx-base-fp-bad", pw(insn(0x7B, dst=10, src=1, off=-7), insn(0x95)), "BAD_STACK"),
    ("stx-dst11", pw(insn(0x7B, dst=11, src=1, off=0), insn(0x95)), "BAD_REG"),
    ("ja-regs", pw(insn(0x05, dst=1, off=0), insn(0x95)), "BAD_INSN"),
    ("ja-oob", pw(insn(0x05, off=5), insn(0x95)), "BAD_JUMP"),
    ("ja-neg-oob", pw(insn(0x05, off=-2), insn(0x95)), "BAD_JUMP"),
    ("jeq-imm-dst11", pw(insn(0x15, dst=11, off=0), insn(0x95), insn(0x95)), "BAD_REG"),
    ("jeq-imm-src", pw(insn(0x15, dst=1, src=1, off=0), insn(0x95), insn(0x95)), "BAD_INSN"),
    ("jeq-reg-imm", pw(insn(0x1D, dst=1, src=2, off=0, imm=1), insn(0x95), insn(0x95)), "BAD_INSN"),
    ("jeq-reg-src11", pw(insn(0x1D, dst=1, src=11, off=0), insn(0x95), insn(0x95)), "BAD_REG"),
    ("call-bad-helper", pw(insn(0x85, imm=4), insn(0x95)), "BAD_HELPER"),
    ("call-ok", pw(insn(0x85, imm=14), insn(0x95)), None),
    ("call-regs", pw(insn(0x85, dst=1, imm=1), insn(0x95)), "BAD_INSN"),
    ("exit-regs", pw(insn(0x95, dst=1)), "BAD_INSN"),
    ("exit-imm", pw(insn(0x95, imm=1)), "BAD_INSN"),
    ("ld64-ok", pw(insn(0x18, dst=1, imm=0x11223344), insn(0x00, imm=0x55667788), insn(0x95)), None),
    ("ld64-last", pw(insn(0x95), insn(0x18, dst=1)), "BAD_INSN"),
    ("ld64-dst10", pw(insn(0x18, dst=10), insn(0x00), insn(0x95)), "BAD_REG"),
    ("ld64-src2", pw(insn(0x18, dst=1, src=2), insn(0x00), insn(0x95)), "BAD_INSN"),
    ("ld64-off", pw(insn(0x18, dst=1, off=1), insn(0x00), insn(0x95)), "BAD_INSN"),
    ("ld64-second-op", pw(insn(0x18, dst=1), insn(0xB7, dst=0), insn(0x95)), "BAD_INSN"),
    ("ld64-map-ok", blob(sec(2, 0, "m", MDEF, sec_id=1),
                         sec(1, 0, "p", insn(0x18, dst=1, src=1, imm=1) + insn(0x00) + insn(0x95))), None),
    ("ld64-map-unknown", pw(insn(0x18, dst=1, src=1, imm=9), insn(0x00), insn(0x95)), "BAD_INSN"),
    ("ld64-map-second-imm", blob(sec(2, 0, "m", MDEF, sec_id=1),
                                 sec(1, 0, "p", insn(0x18, dst=1, src=1, imm=1) + insn(0x00, imm=1) + insn(0x95))), "BAD_INSN"),
    ("jump-into-second", pw(insn(0x05, off=1), insn(0x18, dst=1), insn(0x00), insn(0x95)), "BAD_JUMP"),
    ("loop-ja-self", pw(insn(0x05, off=-1)), "LOOP_DETECTED"),
    ("loop-back", pw(insn(0x05, off=0), insn(0x05, off=-2)), "LOOP_DETECTED"),
    ("fallthrough", pw(insn(0xB7, dst=0, imm=1)), "FALLTHROUGH_EXIT"),
    ("cond-fallthrough", pw(insn(0x15, dst=1, off=0), insn(0x95)), None),
    ("cond-fall-out", pw(insn(0xB7, dst=0, imm=1), insn(0x15, dst=1, off=-1)), "FALLTHROUGH_EXIT"),
    ("ld64-fall-out", pw(insn(0x18, dst=1), insn(0x00)), "FALLTHROUGH_EXIT"),
    ("unreachable-loop-ok", pw(insn(0x95), insn(0x05, off=-1)), None),
    ("ja-fwd-ok", pw(insn(0x05, off=1), insn(0xB7, dst=0, imm=1), insn(0x95)), None),
    ("lz-dist0", blob(LZ_MD, lzsec(bytes([0x80, 0x00, 0x00]), 12), PROGS), "BAD_BITSTREAM"),
    ("lz-dist-over-window", blob(LZ_MD, lzsec(bytes([0x03]) + b"abcd" + bytes([0x80, 0x80, 0x01]), 12), PROGS), "BAD_BITSTREAM"),
    ("lz-dist-over-pos", blob(LZ_MD, lzsec(bytes([0x80, 0x04, 0x00]), 12), PROGS), "BAD_BITSTREAM"),
    ("lz-trunc-lit", blob(LZ_MD, lzsec(bytes([0x05]) + b"ab", 12), PROGS), "BAD_BITSTREAM"),
    ("lz-trunc-dist", blob(LZ_MD, lzsec(bytes([0x03]) + b"abcd" + bytes([0x80, 0x00]), 12), PROGS), "BAD_BITSTREAM"),
    ("lz-bomb", blob(LZ_MD, lzsec(bytes([0x03]) + b"abcd" + bytes([0x8F, 0x00, 0x04]), 12), PROGS), "BOMB_LIMIT"),
    ("lz-leftover", blob(LZ_MD, lzsec(bytes([0x0B]) + b"abcdefghijkl" + b"\x00", 12), PROGS), "BAD_BITSTREAM"),
    ("lz-size-mismatch", blob(LZ_MD, lzsec(bytes([0x03]) + b"abcd", 12), PROGS), "SIZE_MISMATCH"),
    ("lz-ok", blob(LZ_MD, sec(3, 1, "d", struct.pack("<I", 1) + struct.pack("<I", 0) + b"ABCD",
                              comp=bytes([0x0B]) + struct.pack("<I", 1) + struct.pack("<I", 0) + b"ABCD", sec_id=1), PROGS), None),
    ("lz-ok-backref", blob(sec(2, 0, "m", struct.pack("<IIII", 1, 4, 4, 4), sec_id=1),
                           sec(3, 1, "d", b"\x01\x00\x00\x00ABCDABCD",
                               comp=bytes([0x07]) + b"\x01\x00\x00\x00ABCD" + bytes([0x81, 0x00, 0x04]),
                               sec_id=1), PROGS), None),
    ("sec-bomb", blob(sec(1, 0, "p", b"", raw_len=5 * 1024 * 1024, comp_len=0, crc=0)), "BOMB_LIMIT"),
]


class TestFaults(unittest.TestCase):
    def run_case(self, data, code):
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "c.ebpf"
            fp.write_bytes(data)
            r = subprocess.run([str(BIN), "verify", str(fp)], capture_output=True, text=True, check=False)
            d = json.loads(r.stdout.strip())
            if code is None:
                self.assertEqual(r.returncode, 0, d)
                self.assertTrue(d["ok"])
            else:
                self.assertEqual(r.returncode, 1, d)
                self.assertEqual(d["error"], code)

    def test_all_faults(self):
        for name, data, code in CASES:
            with self.subTest(name=name):
                self.run_case(data, code)


if __name__ == "__main__":
    unittest.main()
