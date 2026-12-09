import json
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = str(ROOT / "msgpackx")

FNV_OFFSET = 0xcbf29ce484222325
FNV_PRIME = 0x100000001b3
MASK64 = (1 << 64) - 1


def fnv1a(data, h=FNV_OFFSET):
    for b in data:
        h ^= b
        h = (h * FNV_PRIME) & MASK64
    return h


def rec(codec, raw, comp=None):
    if comp is None:
        comp = raw
    return struct.pack("<BBIII", codec, 0, len(raw), len(comp),
                       zlib.crc32(raw) & 0xFFFFFFFF) + comp


def arch(records):
    out = bytearray(b"MPKA01\x00\x00" + struct.pack("<II", len(records), 0))
    for r in records:
        out += r
    return bytes(out)


payloads = [
    b"\x82\xA1a\x01\xA1b\x92\xC3\xA2hi",
    b"\xCB\x3F\xF0\x00\x00\x00\x00\x00\x00",
    b"\xCF\xFF\xFF\xFF\xFF\xFF\xFF\xFF\xFF",
    b"\xD3\x80\x00\x00\x00\x00\x00\x00\x00",
    b"\xC5\x10\x00" + bytes(range(256)) * 16,
    b"\x94\xC0\xC2\xC3\x2A",
]
blob = arch([rec(0, p) for p in payloads])
with tempfile.TemporaryDirectory() as td:
    p = Path(td) / "x.mpk"
    p.write_bytes(blob)
    r = subprocess.run([BIN, "decode", str(p)], capture_output=True, text=True)
    print(r.stdout.strip())
    assert r.returncode == 0 and r.stderr == ""
    d = json.loads(r.stdout)
    expect_digest = "%016x" % fnv1a(b"".join(payloads))
    assert d["digest"] == expect_digest, (d["digest"], expect_digest)
    assert d["raw_bytes"] == sum(len(x) for x in payloads)
    print("digest cross-check OK:", expect_digest)

# 与压缩记录混合，CRC 由 zlib 独立计算，压缩流由 C 基准生成并经 bench 路径
r2 = subprocess.run([BIN, "bench"], capture_output=True, text=True)
db = json.loads(r2.stdout)
assert db["ok"] and db["raw_bytes"] >= 33554432
print("bench size OK:", db["raw_bytes"])
