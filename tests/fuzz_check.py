import os
import random
import struct
import subprocess
import sys
from pathlib import Path

_TMP = Path(__file__).resolve().parent.parent / ".tmp" / "pytmp"
_TMP.mkdir(parents=True, exist_ok=True)
os.environ["TMPDIR"] = str(_TMP)

BIN = os.environ.get("TLSREC_BIN") or str(
    Path(__file__).resolve().parent.parent /
    ("tlsrec_asan" if os.environ.get("TLSREC_ASAN") == "1" else "tlsrec"))

CTYPES = [20, 21, 22, 23, 23, 23, 99, 22]
VERS = [0x0303, 0x0303, 0x0301, 0x0304]


def rnd_record(rng):
    ct = rng.choice(CTYPES)
    ver = rng.choice(VERS)
    n = rng.choice([0, 1, 2, 3, rng.randrange(0, 400), 16384, 16385])
    n = min(n, 17000)
    body = bytes(rng.randrange(256) for _ in range(min(n, 600)))
    if n > len(body):
        body += b"\x00" * (n - len(body))
    return struct.pack(">BHH", ct, ver, n) + body


def rnd_frame(rng, cid, eof=False):
    flags = 1 if eof else rng.choice([0, 0, 0, 0, 0x02, 0x80])
    rsv = rng.choice([0, 0, 0, 1])
    c = rng.choice([cid, rng.randrange(0, 70)])
    payload = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 300)))
    return struct.pack(">2sBBHH", b"TL", flags, rsv, c, len(payload)) + payload


def run(path, *args):
    r = subprocess.run([BIN, "parse", str(path)] + list(args),
                       capture_output=True)
    return r.returncode, r.stdout, r.stderr


def main():
    rng = random.Random(20261209)
    work = _TMP / "fuzz"
    work.mkdir(exist_ok=True)
    fails = 0
    for it in range(60):
        stream = bytearray()
        conns = rng.randrange(1, 12)
        for _ in range(rng.randrange(1, 80)):
            cid = rng.randrange(0, 64)
            # 一半概率构造合法帧, 一半随机畸形帧
            if rng.random() < 0.7:
                rec = rnd_record(rng)
                # 随机把记录切成多个外层帧
                while rec:
                    cut = rng.randrange(1, len(rec) + 1)
                    stream += struct.pack(">2sBBHH", b"TL", 0, 0, cid, cut)
                    stream += rec[:cut]
                    rec = rec[cut:]
            else:
                stream += rnd_frame(rng, cid)
        # 随机 EOF 一部分连接
        for c in rng.sample(range(64), rng.randrange(0, 5)):
            stream += struct.pack(">2sBBHH", b"TL", 1, 0, c, 0)
        p = work / ("f%d.bin" % it)
        p.write_bytes(bytes(stream))

        base = run(p)
        variants = [
            run(p, "--chunk-size", "1"),
            run(p, "--chunk-size", "7"),
            run(p, "--rand-chunk", "1", "1"),
            run(p, "--rand-chunk", str(rng.randrange(1, 1 << 30)), "3"),
            run(p, "--rand-chunk", "555", "64"),
            run(p, "--rand-chunk", "9", "257"),
        ]
        for j, v in enumerate(variants):
            if v[:2] != base[:2]:   # rc 与 stdout 必须严格一致
                print("INVARIANCE FAIL iter=%d variant=%d rc %s vs %s"
                      % (it, j, base[0], v[0]))
                fails += 1
                break
        # ASan/UBSan 任何 stderr 诊断都算失败 (xcrun 噪音除外)
        diag = b"\n".join(l for l in base[2].splitlines()
                          if b"xcrun" not in l and l.strip())
        if diag:
            print("SANITIZER/STDERR FAIL iter=%d: %r" % (it, diag[:300]))
            fails += 1
    print("FUZZ DONE iterations=60 fails=%d" % fails)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
