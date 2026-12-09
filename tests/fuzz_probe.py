import json
import os
import random
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "msgpackx_asan")
N = int(sys.argv[2]) if len(sys.argv) > 2 else 5000
env = dict(os.environ)
env["ASAN_OPTIONS"] = "detect_leaks=0:abort_on_error=1"
rng = random.Random(20261209)

# 含部分合法结构，便于变异
good_raw = [
    b"\x82\xA1a\x01\xA1b\x92\xC3\xA2hi",
    b"\x93\x01\xCB\x3F\xF0\x00\x00\x00\x00\x00\x00\xA3\xE2\x82\xAC",
    b"\x81\xA2k1\x92\xC2\xC0",
    b"\xDC\x00\x10" + b"\x01" * 16,
    b"\xDE\x00\x10" + b"".join(b"\xA1" + bytes([0x61 + (i % 26)]) + b"\x01" for i in range(16)),
]


def rec(codec, raw, comp=None):
    if comp is None:
        comp = raw
    crc = zlib.crc32(raw) & 0xFFFFFFFF
    return struct.pack("<BBIII", codec, 0, len(raw), len(comp), crc) + comp


def arch(recs):
    out = bytearray(b"MPKA01\x00\x00" + struct.pack("<II", len(recs), 0))
    for r in recs:
        out += r
    return bytes(out)

seeds = [arch([rec(0, r)]) for r in good_raw]
seeds.append(b"")
seeds.append(b"MPKA01\x00\x00" + struct.pack("<II", 1, 0))

crashes = 0
san = 0
with tempfile.TemporaryDirectory() as td:
    p = Path(td) / "f.mpk"
    for i in range(N):
        mode = rng.randrange(4)
        if mode == 0:
            blob = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 4000)))
        elif mode == 1:
            base = rng.choice(seeds)
            blob = base[:rng.randrange(0, max(1, len(base)))]
        elif mode == 2:
            b = bytearray(rng.choice(seeds))
            for _ in range(rng.randrange(1, 8)):
                if b:
                    b[rng.randrange(len(b))] = rng.randrange(256)
            blob = bytes(b)
        else:
            # 随机记录头 + 随机负载
            rc = rng.randrange(1, 4)
            out = bytearray(b"MPKA01\x00\x00" + struct.pack("<II", rc, 0))
            for _ in range(rc):
                rl = rng.randrange(0, 300)
                cl = rng.randrange(0, 300)
                codec = rng.randrange(0, 3)
                out += struct.pack("<BBIII", codec, rng.randrange(0, 2), rl, cl,
                                   rng.randrange(1 << 32))
                out += bytes(rng.randrange(256) for _ in range(cl))
            blob = bytes(out)
        p.write_bytes(blob)
        r = subprocess.run([BIN, "decode", str(p)], capture_output=True, text=True, env=env)
        if r.returncode not in (0, 1, 2):
            crashes += 1
            print("CRASH rc=", r.returncode, "blob=", blob[:40].hex())
        if r.stderr.strip():
            san += 1
            print("SANITIZER:", r.stderr[:300])
        if r.returncode in (0, 1):
            try:
                d = json.loads(r.stdout)
                assert "ok" in d
            except Exception as e:
                crashes += 1
                print("BAD JSON:", e, r.stdout[:100])

print("iterations=%d crashes=%d sanitizer_lines=%d" % (N, crashes, san))
sys.exit(1 if crashes or san else 0)
