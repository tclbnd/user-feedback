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


def run(data, *args):
    p = _TMP / "edge.bin"
    p.write_bytes(data)
    r = subprocess.run([BIN, "parse", str(p)] + list(args),
                       capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr


fails = []


def expect(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, detail)
    if not cond:
        fails.append(name)


# 1) 死连接后续所有帧被忽略, 且不影响其他连接
data = (frame(1, record(99, b"x"))           # conn1 致命协议错误
        + frame(1, record(23, b"late"))      # 必须被忽略
        + frame(1, b"", flags=1)             # EOF 也被忽略, 无 fin
        + frame(2, record(23, b"ok"), flags=1))
rc, out, err = run(data)
lines = [l for l in out.splitlines() if l]
expect("dead conn ignores later frames",
       rc == 0 and len(lines) == 3
       and '"code":"BAD_RECORD_TYPE"' in lines[0]
       and '"conn":2' in lines[1] and '"fin"' in lines[2], lines)

# 2) 恰好 16384 的记录合法, 16385 在仅记录头时即报错
ok = record(23, b"a" * 16384)
rc, out, err = run(frame(0, ok, flags=1))
expect("16384 record accepted", rc == 0 and '"bytes":16384' in out)
hdr_bad = struct.pack(">BHH", 23, 0x0303, 16385)
rc, out, err = run(frame(0, hdr_bad))
expect("16385 header-only rejected",
       rc == 0 and '"RECORD_OVERFLOW"' in out)

# 3) 全部 64 连接各自 fin, 顺序与编号正确
data = b"".join(frame(c, record(23, bytes([c])), flags=1) for c in range(64))
rc, out, err = run(data, "--chunk-size", "1")
fins = [l for l in out.splitlines() if '"fin"' in l]
expect("64 fins under byte-feed", len(fins) == 64
       and all(('"conn":%d' % c) in fins[c] for c in range(64)))

# 4) CCS 记录跨字节分片仍精确识别
rc1, o1, _ = run(frame(0, record(20, b"\x01"), flags=1))
rc2, o2, _ = run(frame(0, record(20, b"\x01"), flags=1), "--chunk-size", "1")
rc3, o3, _ = run(frame(0, record(20, b"\x01"), flags=1),
                 "--rand-chunk", "123", "2")
expect("ccs chunk invariance", (rc1, o1) == (rc2, o2) == (rc3, o3)
       and '"ccs"' in o1)

# 5) 遗留版本 0x0301 合法, 0x0302 非法
rc, out, _ = run(frame(0, record(23, b"v", ver=0x0301), flags=1))
expect("legacy 0x0301 accepted", '"app_data"' in out)
rc, out, _ = run(frame(0, record(23, b"v", ver=0x0302), flags=1))
expect("0x0302 rejected", '"BAD_VERSION"' in out)

# 6) 外层帧 payload 声明长度超过实际 -> 流尾截断 rc=1
data = b"TL\x00\x00\x00\x01\x00\x05\xaa\xbb"
rc, out, _ = run(data)
expect("outer truncated payload rc1", rc == 1)

# 7) EOF 帧同时携带正常 payload, 数据先处理再 fin
rc, out, _ = run(frame(0, record(23, b"xy"), flags=1), "--chunk-size", "3")
types = [l for l in out.splitlines()]
expect("eof frame with payload",
       '"app_data"' in types[0] and '"fin"' in types[1], types)

# 8) 握手消息体恰好 65536 合法 (分多条记录送达)
body = b"q" * 65536
m = bytes([20]) + struct.pack(">I", len(body))[1:4] + body
pieces = [m[i:i + 16000] for i in range(0, len(m), 16000)]
data = b"".join(frame(0, record(22, p)) for p in pieces) + frame(0, b"", flags=1)
rc, out, _ = run(data)
expect("65536 handshake body accepted",
       rc == 0 and '"bytes":65536' in out and '"fin"' in out)

# 9) 同流两种随机切分 + 逐字节三方一致
rc_a, o_a, _ = run(data, "--rand-chunk", "1", "5")
rc_b, o_b, _ = run(data, "--rand-chunk", "2", "11")
rc_c, o_c, _ = run(data, "--chunk-size", "1")
expect("large handshake invariance",
       (rc_a, o_a) == (rc_b, o_b) == (rc_c, o_c))

print("EDGE DONE fails=%d" % len(fails))
sys.exit(1 if fails else 0)
