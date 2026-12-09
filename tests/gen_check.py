#!/usr/bin/env python3
"""手工验证脚本: 覆盖任意分片一致性/多连接隔离/记录层与握手重组校验。"""
import json
import os
import struct
import subprocess
import sys
import tempfile
import contextlib
from pathlib import Path

# 沙箱环境下系统默认临时目录可能不可写, 固定使用工作区私有临时目录
_TMP = Path(__file__).resolve().parent.parent / ".tmp" / "pytmp"
_TMP.mkdir(parents=True, exist_ok=True)
os.environ["TMPDIR"] = str(_TMP)
tempfile.tempdir = str(_TMP)


@contextlib.contextmanager
def contextlib_context():
    d = tempfile.mkdtemp()
    try:
        yield d
    finally:
        shutil_rmtree(d)


def shutil_rmtree(d):
    for root, dirs, files in os.walk(d, topdown=False):
        for f in files:
            try:
                os.unlink(os.path.join(root, f))
            except OSError:
                pass
        for dd in dirs:
            try:
                os.rmdir(os.path.join(root, dd))
            except OSError:
                pass
    try:
        os.rmdir(d)
    except OSError:
        pass

BIN = os.environ.get("TLSREC_BIN") or str(
    Path(__file__).resolve().parent.parent /
    ("tlsrec_asan" if os.environ.get("TLSREC_ASAN") == "1" else "tlsrec"))
ASAN = str(Path(__file__).resolve().parent.parent / "tlsrec_asan")


def frame(cid, body, flags=0):
    return struct.pack(">2sBBHH", b"TL", flags, 0, cid, len(body)) + body


def record(ctype, body, ver=0x0303):
    return struct.pack(">BHH", ctype, ver, len(body)) + body


def hs(msg_type, body):
    return struct.pack(">BI", msg_type, len(body))[0:1] + struct.pack(">I", len(body))[1:4] + body


def ch_body(exts=b"", sid=b"", cs=b"\x13\x01"):
    # ver(2) + random(32) + sid_len/sid + cs_len/cs + comp + ext_total/exts
    return (b"\x03\x03" + bytes(range(32)) + bytes([len(sid)]) + sid
            + struct.pack(">H", len(cs)) + cs + b"\x01\x00"
            + struct.pack(">H", len(exts)) + exts)


def sh_body(exts=b"", sid=b""):
    return (b"\x03\x03" + bytes(range(32)) + bytes([len(sid)]) + sid
            + b"\x13\x01" + b"\x00"
            + struct.pack(">H", len(exts)) + exts)


def ext(t, data):
    return struct.pack(">HH", t, len(data)) + data


def run(path, *args, binpath=BIN):
    r = subprocess.run([binpath, "parse", str(path)] + list(args),
                       capture_output=True, text=True)
    evs = [json.loads(l) for l in r.stdout.splitlines() if l.strip()]
    return r.returncode, evs, r.stderr


def main():
    fails = []

    def check(name, cond, detail=""):
        print(("PASS" if cond else "FAIL"), name, detail)
        if not cond:
            fails.append(name)

    with contextlib_context() as td:
        td = Path(td)

        # 1) 基础混合流: ccs + app_data + fin, 三种分片严格一致
        p = td / "basic.bin"
        p.write_bytes(frame(1, record(20, b"\x01") + record(23, b"hello tls"), flags=1))
        rc0, e0, err0 = run(p)
        rc1, e1, _ = run(p, "--chunk-size", "1")
        rc2, e2, _ = run(p, "--rand-chunk", "7", "3")
        rc3, e3, _ = run(p, "--rand-chunk", "99", "13")
        check("basic rc/quiet", rc0 == 0 and err0 == "", f"rc={rc0} err={err0!r}")
        check("basic events", [e["type"] for e in e0] == ["ccs", "app_data", "fin"])
        check("chunk invariance", (rc0, e0) == (rc1, e1) == (rc2, e2) == (rc3, e3))

        # 2) 多连接 (含 >8) 交错且不串路
        stream = b""
        for i in range(64):
            stream += frame(i, record(23, b"c%02d" % i))
        stream += frame(63, record(23, b"last"), flags=1)
        p = td / "multi.bin"
        p.write_bytes(stream)
        rc, evs, _ = run(p, "--rand-chunk", "3", "7")
        conns = sorted(set(e["conn"] for e in evs if e["type"] == "app_data"))
        check("64 conns parsed", rc == 0 and conns == list(range(64)))
        last = [e for e in evs if e["type"] == "fin"]
        check("conn63 fin isolated", len(last) == 1 and last[0]["conn"] == 63)
        # 每条 app_data 负载摘要独立正确
        import hashlib
        def fnv(b):
            h = 0xcbf29ce484222325
            for x in b:
                h ^= x
                h = (h * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
            return "%016x" % h
        ok_hash = all(next(e["hash"] for e in evs
                           if e["type"] == "app_data" and e["conn"] == i
                           and e.get("bytes") == 3) == fnv(b"c%02d" % i)
                      for i in range(64))
        check("per-conn payload hashes", ok_hash)

        # 3) 跨记录握手重组: 一条 Finished 拆到 3 条记录
        hs_body = b"finish-body-0123456789"   # 22 字节
        msg = hs(20, hs_body)
        chunks = [msg[:2], msg[2:6], msg[6:]]
        stream = b"".join(frame(5, record(22, c)) for c in chunks) + frame(5, b"", flags=1)
        p = td / "hs_cross.bin"
        p.write_bytes(stream)
        rc, evs, _ = run(p)
        hs_evs = [e for e in evs if e["type"] == "handshake"]
        check("cross-record handshake", rc == 0 and len(hs_evs) == 1
              and hs_evs[0]["msg_type"] == 20 and hs_evs[0]["bytes"] == len(hs_body)
              and hs_evs[0]["hash"] == fnv(hs_body))

        # 4) 单记录内多条握手消息不丢弃
        two = hs(20, b"aaaa") + hs(20, b"bbbbbbbb")
        p = td / "hs_multi.bin"
        p.write_bytes(frame(2, record(22, two), flags=1))
        rc, evs, _ = run(p)
        hv = [e for e in evs if e["type"] == "handshake"]
        check("multiple hs in one record", rc == 0 and len(hv) == 2
              and [e["bytes"] for e in hv] == [4, 8])

        # 5) 未闭合握手期间穿插 app_data / alert
        partial = hs(20, b"x" * 10)[:6]
        p = td / "interleave.bin"
        p.write_bytes(frame(3, record(22, partial) + record(23, b"app")))
        rc, evs, _ = run(p)
        check("interleaved appdata", rc == 0
              and evs[-1]["type"] == "error"
              and evs[-1]["code"] == "INTERLEAVED_HANDSHAKE"
              and evs[-1]["conn"] == 3)

        p = td / "interleave2.bin"
        p.write_bytes(frame(3, record(22, partial) + record(21, b"\x02\x28")))
        rc, evs, _ = run(p)
        check("interleaved alert",
              evs[-1]["code"] == "INTERLEAVED_HANDSHAKE")

        # 6) 零长度 alert / handshake
        p = td / "zero_alert.bin"
        p.write_bytes(frame(4, record(21, b""), flags=1))
        rc, evs, _ = run(p)
        check("zero-length alert", evs[-1]["code"] == "ZERO_LENGTH_RECORD")
        p = td / "zero_hs.bin"
        p.write_bytes(frame(4, record(22, b""), flags=1))
        rc, evs, _ = run(p)
        check("zero-length handshake", evs[-1]["code"] == "ZERO_LENGTH_RECORD")

        # 7) 超 16384 记录长度 / 非法类型 / 遗留版本
        p = td / "over.bin"
        p.write_bytes(frame(0, struct.pack(">BHH", 23, 0x0303, 16385)))
        rc, evs, _ = run(p)
        check("record overflow", evs[-1]["code"] == "RECORD_OVERFLOW")

        p = td / "badtype.bin"
        p.write_bytes(frame(0, record(99, b"x"), flags=1))
        rc, evs, _ = run(p)
        check("bad record type", evs[-1]["code"] == "BAD_RECORD_TYPE")

        p = td / "badver.bin"
        p.write_bytes(frame(0, record(23, b"x", ver=0x0304), flags=1))
        rc, evs, _ = run(p)
        check("bad version", evs[-1]["code"] == "BAD_VERSION")

        # 8) CCS / Alert 非法内容
        p = td / "ccs.bin"
        p.write_bytes(frame(0, record(20, b"\x02"), flags=1))
        rc, evs, _ = run(p)
        check("bad ccs", evs[-1]["code"] == "BAD_CCS")
        p = td / "alert.bin"
        p.write_bytes(frame(0, record(21, b"\x03\x28"), flags=1))
        rc, evs, _ = run(p)
        check("bad alert level", evs[-1]["code"] == "BAD_ALERT")
        p = td / "alert3.bin"
        p.write_bytes(frame(0, record(21, b"\x02\x28\x00"), flags=1))
        rc, evs, _ = run(p)
        check("bad alert len", evs[-1]["code"] == "BAD_ALERT")

        # 9) Hello: 重复扩展 / 长度越界 / 尾随字节
        good_exts = ext(0x000a, b"\x00") + ext(0x002b, b"\x01\x02")
        p = td / "hello_ok.bin"
        p.write_bytes(frame(0, record(22, hs(1, ch_body(good_exts))), flags=1))
        rc, evs, _ = run(p)
        check("valid clienthello", rc == 0 and evs[0]["type"] == "handshake"
              and evs[0]["exts"] == 1, str(evs[:2]))

        dup = ext(0x000a, b"\x00") + ext(0x000a, b"\x01")
        p = td / "hello_dup.bin"
        p.write_bytes(frame(0, record(22, hs(1, ch_body(dup)))))
        rc, evs, _ = run(p)
        check("duplicate extension", evs[-1]["code"] == "DUPLICATE_EXTENSION")

        # ext_total 声明过大
        body = ch_body(ext(1, b"\x00"))
        body = body[:-4] + struct.pack(">H", 99) + ext(1, b"\x00")
        p = td / "hello_oob.bin"
        p.write_bytes(frame(0, record(22, hs(1, body))))
        rc, evs, _ = run(p)
        check("extension overflow", evs[-1]["code"] == "BAD_EXTENSIONS")

        # 尾随冗余字节: ext_total 比实际扩展短
        body = ch_body(good_exts)
        body = body[:-len(good_exts)-2] + struct.pack(">H", 3) + good_exts
        p = td / "hello_trail.bin"
        p.write_bytes(frame(0, record(22, hs(1, body))))
        rc, evs, _ = run(p)
        check("extension trailing bytes", evs[-1]["code"] == "BAD_EXTENSIONS")

        # 扩展数据自身越界
        bad = struct.pack(">HH", 1, 10) + b"\x00"
        p = td / "hello_extcut.bin"
        p.write_bytes(frame(0, record(22, hs(1, ch_body(bad)))))
        rc, evs, _ = run(p)
        check("extension data truncated", evs[-1]["code"] == "BAD_EXTENSIONS")

        # ServerHello 路径
        p = td / "sh_ok.bin"
        p.write_bytes(frame(0, record(22, hs(2, sh_body(good_exts))), flags=1))
        rc, evs, _ = run(p)
        check("valid serverhello", rc == 0 and evs[0]["exts"] == 1, str(evs[:2]))

        # 10) 握手类型/长度非法
        p = td / "hs_type.bin"
        p.write_bytes(frame(0, record(22, hs(99, b"x")), flags=1))
        rc, evs, _ = run(p)
        check("bad handshake type", evs[-1]["code"] == "BAD_HANDSHAKE_TYPE")

        big = hs(20, b"z" * 65537)
        # 每条 TLS 记录负载 <= 16384, 握手消息跨多条记录
        parts = [big[i:i + 8192] for i in range(0, len(big), 8192)]
        p = td / "hs_big.bin"
        p.write_bytes(b"".join(frame(0, record(22, q)) for q in parts)
                      + frame(0, b"", flags=1))
        rc, evs, _ = run(p)
        check("handshake overflow", evs[-1]["code"] == "HANDSHAKE_OVERFLOW")

        # 11) EOF 碎片: 未闭合记录 / 未闭合握手
        p = td / "trunc_rec.bin"
        p.write_bytes(frame(0, record(23, b"abc")[:7], flags=1))
        rc, evs, _ = run(p)
        check("truncated record", rc == 0
              and evs[-1]["code"] == "TRUNCATED_RECORD")

        p = td / "trunc_hs.bin"
        p.write_bytes(frame(0, record(22, hs(20, b"abcdefgh")[:5]), flags=1))
        rc, evs, _ = run(p)
        check("truncated handshake",
              evs[-1]["code"] == "TRUNCATED_HANDSHAKE")

        # 12) 单连接隔离: 连接 1 出错不影响连接 2; 三种分片一致
        good = frame(2, record(23, b"fine")) + frame(2, b"", flags=1)
        stream = frame(1, record(99, b"x")) + good
        p = td / "isolate.bin"
        p.write_bytes(stream)
        outs = [run(p), run(p, "--chunk-size", "1"),
                run(p, "--rand-chunk", "5", "4"),
                run(p, "--rand-chunk", "11", "64")]
        same = all(o == outs[0] for o in outs)
        rc, evs, _ = outs[0]
        check("error isolation + invariance", same and rc == 0
              and [e for e in evs if e["conn"] == 1][-1]["code"] == "BAD_RECORD_TYPE"
              and [e["type"] for e in evs if e["conn"] == 2] == ["app_data", "fin"])

        # 13) 外层致命错误: 魔数/保留位/flags 高位/cid 越界 -> rc 1
        for name, raw in [
            ("magic", b"XX\x00\x00\x00\x00\x00\x00"),
            ("reserved", b"TL\x00\x01\x00\x00\x00\x00"),
            ("flags", b"TL\x02\x00\x00\x00\x00\x00"),
            ("cid", b"TL\x00\x00\x00\x40\x00\x00"),
        ]:
            q = td / ("outer_" + name + ".bin")
            q.write_bytes(raw)
            rc, _, _ = run(q)
            check("fatal outer " + name, rc == 1)

        # 14) 流尾外层帧不完整 -> rc 1
        p = td / "outer_trunc.bin"
        p.write_bytes(b"TL\x00\x00\x00\x01\x00\x05\xaa")
        rc, _, _ = run(p)
        check("truncated outer frame", rc == 1)

        # 15) 空 app_data 合法; 空文件 rc0 无输出
        p = td / "emptyapp.bin"
        p.write_bytes(frame(0, record(23, b""), flags=1))
        rc, evs, _ = run(p)
        check("zero-length appdata ok", rc == 0
              and evs[0]["type"] == "app_data" and evs[0]["bytes"] == 0
              and evs[1]["type"] == "fin")
        p = td / "empty.bin"
        p.write_bytes(b"")
        rc, evs, err = run(p)
        check("empty file", rc == 0 and evs == [] and err == "")

        # 16) 大流量逐字节 vs 整块一致 (含跨记录握手、多连接交错)
        stream = b""
        for i in range(20):
            c = i % 9
            m = hs(20, bytes([c]) * (300 + i * 7))
            cut = 1 + (i * 13) % (len(m) - 1)
            stream += frame(c, record(22, m[:cut]))
            stream += frame(c, record(22, m[cut:]))
            stream += frame(c, record(23, b"p" * (i + 1)))
        stream += b"".join(frame(c, b"", flags=1) for c in range(9))
        p = td / "big.bin"
        p.write_bytes(stream)
        a = run(p)
        b = run(p, "--chunk-size", "1")
        d = run(p, "--rand-chunk", "42", "17")
        check("big stream invariance", a == b == d and a[0] == 0,
              f"events={len(a[1])}")

    print()
    if fails:
        print("FAILURES:", fails)
        sys.exit(1)
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
