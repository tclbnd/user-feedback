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


if __name__ == "__main__":
    unittest.main()
