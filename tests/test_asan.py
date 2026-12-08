import json
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rpccodec_asan"


def pack_single(raw: bytes, comp: bytes, codec: int) -> bytes:
    hdr12 = b"RPK2" + struct.pack("<HHI", 2, 0, 1)
    out = bytearray(hdr12 + struct.pack("<I", zlib.crc32(hdr12) & 0xFFFFFFFF))
    crc = zlib.crc32(raw) & 0xFFFFFFFF
    out += struct.pack("<IIBBHI", len(raw), len(comp), codec, 0, 0, crc)
    out += comp
    return bytes(out)


def main():
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        # 1. Valid overlapping LZ77 match (RLE style dist=1, len=18)
        raw = bytes([3, 19]) + b"A" * 19
        # literals: [3, 19, 'A'] (len 3 -> tag 0x02), then match len=18 (code=15 -> 0xF8), dist=1 (0)
        comp = bytes([0x02, 3, 19, ord("A"), 0x80 | (15 << 3), 0x00])
        p_ok = d / "overlap.rpk"
        p_ok.write_bytes(pack_single(raw, comp, 1))
        r1 = subprocess.run([str(BIN), "decode", str(p_ok)], capture_output=True, text=True)
        if r1.returncode != 0 or not json.loads(r1.stdout).get("ok"):
            sys.exit(f"valid overlap failed: {r1.returncode} {r1.stdout} {r1.stderr}")

        # 2. Malformed LZ77 back-reference beyond start
        p_oob = d / "oob_dist.rpk"
        bad_comp = bytes([0x00, 0x41, 0x80 | (3 << 3), 0x05])
        p_oob.write_bytes(pack_single(b"A" * 10, bad_comp, 1))
        r2 = subprocess.run([str(BIN), "decode", str(p_oob)], capture_output=True, text=True)
        if r2.returncode != 1 or "AddressSanitizer" in r2.stderr or "runtime error" in r2.stderr:
            sys.exit(f"oob_dist failed: rc={r2.returncode} {r2.stderr[:300]}")

        # 3. Malformed LEB128 over-shift (7 continuation bytes + terminator)
        p_leb = d / "bad_leb.rpk"
        bad_tlv = bytes([2, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x01])
        p_leb.write_bytes(pack_single(bad_tlv, bad_tlv, 0))
        r3 = subprocess.run([str(BIN), "decode", str(p_leb)], capture_output=True, text=True)
        if r3.returncode != 1 or "runtime error" in r3.stderr or "AddressSanitizer" in r3.stderr:
            sys.exit(f"bad_leb failed: rc={r3.returncode} {r3.stderr[:300]}")

        # 4. Malformed 32-bit length wraparound (pos + 0xFFFFFFFF wraps)
        p_wrap = d / "wrap.rpk"
        wrap_tlv = bytes([2, 0xFF, 0xFF, 0xFF, 0xFF, 0x0F, 0xAA])
        p_wrap.write_bytes(pack_single(wrap_tlv, wrap_tlv, 0))
        r4 = subprocess.run([str(BIN), "decode", str(p_wrap)], capture_output=True, text=True)
        if r4.returncode != 1 or "AddressSanitizer" in r4.stderr:
            sys.exit(f"wrap failed: rc={r4.returncode} {r4.stderr[:300]}")

    print("asan adversarial checks passed")


if __name__ == "__main__":
    main()
