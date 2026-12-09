import os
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


def frame(cid, body, flags=0):
    return struct.pack(">2sBBHH", b"TL", flags, 0, cid, len(body)) + body


def record(ctype, body, ver=0x0303):
    return struct.pack(">BHH", ctype, ver, len(body)) + body


def hs(t, b):
    return bytes([t]) + struct.pack(">I", len(b))[1:4] + b


def main():
    # 构造覆盖所有记录类型、跨记录握手、多连接交错、错误隔离的混合流
    stream = bytearray()
    for c in range(16):
        # 拆到 3 条记录的握手消息
        m = hs(20, bytes([c]) * 5000)
        for cut in (1, 77, len(m)):
            pass
        stream += frame(c, record(22, m[:1]))
        stream += frame(c, record(22, m[1:3000]))
        stream += frame(c, record(22, m[3000:]))
        stream += frame(c, record(20, b"\x01"))
        stream += frame(c, record(21, b"\x01\x00"))
        stream += frame(c, record(23, b"app" * 100))
        stream += frame(c, record(23, b""))
    # 一个会出错的连接 (坏版本), 夹在中间
    stream = stream[:len(stream)//2]
    stream += frame(30, record(23, b"x", ver=0x0304))
    stream += frame(30, record(23, b"ignored"))
    for c in range(16):
        stream += frame(c, b"", flags=1)

    p = _TMP / "diff.bin"
    p.write_bytes(bytes(stream))

    def run(*args):
        r = subprocess.run([BIN, "parse", str(p)] + list(args),
                           capture_output=True)
        return r.returncode, r.stdout, r.stderr

    base = run()
    assert base[2] == b"", base[2]
    fails = 0
    for cs in list(range(1, 40)) + [64, 100, 1000, 65535]:
        v = run("--chunk-size", str(cs))
        if (v[0], v[1]) != (base[0], base[1]):
            print("CHUNK FAIL", cs); fails += 1
    for seed in range(40):
        for mx in (1, 2, 3, 7, 16, 64, 257, 4096):
            v = run("--rand-chunk", str(seed * 131 + 7), str(mx))
            if (v[0], v[1]) != (base[0], base[1]):
                print("RAND FAIL", seed, mx); fails += 1
    print("base events=%d bytes_out=%d rc=%d"
          % (base[1].count(b"\n"), len(base[1]), base[0]))
    print("DIFF DONE fails=%d" % fails)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
