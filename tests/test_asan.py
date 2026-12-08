import json
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "tarpack_asan"


def pack_bits(items):
    buf = bytearray()
    acc = 0
    nb = 0
    for val, bits in items:
        acc |= (val << nb)
        nb += bits
        while nb >= 8:
            buf.append(acc & 0xFF)
            acc >>= 8
            nb -= 8
    if nb > 0:
        buf.append(acc & 0xFF)
    return bytes(buf)


def make_single(name, raw, comp, method):
    hdr12 = b"ARK3" + struct.pack("<HHI", 3, 0, 1)
    out = bytearray(hdr12 + struct.pack("<I", zlib.crc32(hdr12) & 0xFFFFFFFF))
    h = bytearray(128)
    h[:len(name)] = name
    oct_s = f"{len(raw):011o}".encode("ascii")
    h[96:96 + len(oct_s)] = oct_s
    struct.pack_into("<IBBHII", h, 108, len(comp), method, ord("0"), 0, zlib.crc32(raw) & 0xFFFFFFFF, 0)
    struct.pack_into("<I", h, 124, zlib.crc32(h[:124]) & 0xFFFFFFFF)
    out += h + comp
    return bytes(out)


def main():
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        # 1. Valid overlapping bitpack match (dist=1, len=18) -> triggers memcpy-param-overlap in unsafe code
        raw = b"A" * 19
        comp = pack_bits([(0, 1), (ord("A"), 8), (1, 1), (15, 4), (0, 10)])
        p1 = d / "ov.ark"
        p1.write_bytes(make_single(b"a.bin", raw, comp, 1))
        r1 = subprocess.run([str(BIN), "verify", str(p1)], capture_output=True, text=True)
        if r1.returncode != 0 or "Sanitizer" in r1.stderr or not json.loads(r1.stdout).get("ok"):
            sys.exit(f"overlap failed: rc={r1.returncode} err={r1.stderr[:300]}")

        # 2. Truncated bitstream (OOB read)
        p2 = d / "trunc_bit.ark"
        p2.write_bytes(make_single(b"b.bin", b"A" * 20, b"\x00", 1))
        r2 = subprocess.run([str(BIN), "verify", str(p2)], capture_output=True, text=True)
        if r2.returncode != 1 or "Sanitizer" in r2.stderr or "runtime error" in r2.stderr:
            sys.exit(f"trunc_bit failed: rc={r2.returncode} err={r2.stderr[:300]}")

        # 3. Full 64-byte non-NUL-terminated name
        p3 = d / "name64.ark"
        p3.write_bytes(make_single(b"a" * 64, b"x", b"x", 0))
        r3 = subprocess.run([str(BIN), "verify", str(p3)], capture_output=True, text=True)
        if r3.returncode != 0 or "Sanitizer" in r3.stderr:
            sys.exit(f"name64 failed: rc={r3.returncode} err={r3.stderr[:300]}")

    print("asan tarpack checks passed")


if __name__ == "__main__":
    main()
