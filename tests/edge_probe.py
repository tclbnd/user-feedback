import json
import os
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "msgpackx")
fails = []


def run(blob):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "e.mpk"
        p.write_bytes(blob)
        r = subprocess.run([BIN, "decode", str(p)], capture_output=True, text=True)
        return r


def arch(raw, codec=0, comp=None, raw_len_override=None, comp_len_override=None):
    if comp is None:
        comp = raw
    rl = raw_len_override if raw_len_override is not None else len(raw)
    cl = comp_len_override if comp_len_override is not None else len(comp)
    crc = zlib.crc32(raw) & 0xFFFFFFFF
    rec = struct.pack("<BBIII", codec, 0, rl, cl, crc) + comp
    return b"MPKA01\x00\x00" + struct.pack("<II", 1, 0) + rec


def check(name, blob, expect):
    r = run(blob)
    if r.stderr.strip():
        fails.append((name, "SANITIZER", r.stderr[:200]))
        return
    d = json.loads(r.stdout)
    if expect is None:
        if r.returncode != 0 or not d.get("ok"):
            fails.append((name, "expected ok", d))
    else:
        if d.get("error") != expect:
            fails.append((name, "expected " + expect, d))


# 1) 每个单类型字节（无后续负载时：fixint/常量/空容器/空串应通过，其余必须失败但不崩溃）
empty_ok = (0x80, 0x90, 0xA0)
for t in range(256):
    check("typebyte_%02x" % t, arch(bytes([t])),
          None if (t <= 0x7F or t >= 0xE0 or t in (0xC0, 0xC2, 0xC3) or t in empty_ok)
          else "BAD_MSGPACK")

# 2) 各容器类型声明长度但无负载 -> BAD_MSGPACK
for head in [b"\x9F", b"\x8F", b"\xDC\x00\x10", b"\xDD\x00\x01\x00\x00",
             b"\xDE\x00\x10", b"\xDF\x00\x01\x00\x00",
             b"\xDA\x01\x00", b"\xDB\x00\x01\x00\x00",
             b"\xC5\x01\x00", b"\xC6\x00\x01\x00\x00"]:
    check("trunc_" + head.hex(), arch(head), "BAD_MSGPACK")

# 3) 深度边界：数组 31 层 ok / 32 层 DEPTH
check("depth31_arr", arch(b"\x91" * 31 + b"\x01"), None)
check("depth32_arr", arch(b"\x91" * 32 + b"\x01"), "DEPTH_LIMIT")

# 4) 大映射：1000 个随机唯一键，正确排序应通过；交换一对即 NON_CANONICAL
keys = sorted(b"k%08d" % i for i in range(1000))   # 9 字节键
mp = b"\xDE\x03\xE8"
for k in keys:
    mp += b"\xA9" + k + b"\x01"
check("big_map_ok", arch(mp), None)
bad = bytearray(mp)
stride = 1 + 9 + 1
bad[3 + 1:3 + 10], bad[3 + stride + 1:3 + stride + 10] = (
    bad[3 + stride + 1:3 + stride + 10], bad[3 + 1:3 + 10])   # 交换前两个键内容
check("big_map_order", arch(bytes(bad)), "NON_CANONICAL")
dup = bytearray(mp)
dup[3 + stride + 1:3 + stride + 10] = keys[0]                # 第二个键改成第一个键
check("big_map_dup", arch(bytes(dup)), "DUPLICATE_KEY")

# 5) 大字符串 UTF-8 边界：合法 4 字节字符与越界 U+110000
ok_str = b"\xDB\x00\x01\x00\x00" + (b"\xF4\x8F\xBF\xBF" * 16384)
check("big_str_ok", arch(ok_str), None)
bad_str = b"\xDB\x00\x00\x00\x04" + b"\xF4\x90\x80\x80"      # 4B 长度用 str32 -> 非最短前缀
check("str_out_of_range", arch(bad_str), "NON_CANONICAL")

# 6) 浮点全部特殊位模式（f32 exp=255 / f64 exp=2047 的若干代表）
import random
rng = random.Random(7)
for _ in range(200):
    b32 = struct.pack(">I", 0x7F800000 | rng.randrange(0, 0x800000))
    check("f32_nan", arch(b"\xCA" + b32), "NON_CANONICAL")
    b64 = struct.pack(">Q", 0x7FF0000000000000 | rng.randrange(0, 0x100000000))
    check("f64_nan", arch(b"\xCB" + b64), "NON_CANONICAL")
check("f32_negzero", arch(b"\xCA\x80\x00\x00\x00"), "NON_CANONICAL")
check("f64_negzero", arch(b"\xCB\x80\x00\x00\x00\x00\x00\x00\x00"), "NON_CANONICAL")

# 7) LZ：dist 恰好 32768 合法（构造足够长的重复数据）
payload = bytes(range(256)) * 200   # 51200B，周期 256
target = b"\xC5" + struct.pack(">H", len(payload)) + payload
# 手工流：先 32768 字面量（分块），再用 dist=256 回溯直到填满
stream = bytearray()
remaining = len(target)
ip = 0
first = min(32768, remaining)
pos = 0
while pos < first:
    chunk = min(128, first - pos)
    stream.append(chunk - 1)
    stream += target[pos:pos + chunk]
    pos += chunk
remaining -= first
while remaining > 0:
    ml = min(130, remaining)
    stream.append(0x80 | (ml - 3))
    stream += struct.pack(">H", 256)
    remaining -= ml
check("lz_dist256_long", arch(target, codec=1, comp=bytes(stream)), None)

# 8) LZ：dist=32768 边界（窗口最大值），先铺满足够字面量再回溯
body8 = b"A" * (32768 + 130)
t8 = b"\xC5" + struct.pack(">H", len(body8)) + body8
need_lit = len(t8) - 130                    # 含 bin16 头共 32771B 字面量
s8 = bytearray()
pos = 0
while pos < need_lit:
    chunk = min(128, need_lit - pos)
    s8.append(chunk - 1)
    s8 += t8[pos:pos + chunk]
    pos += chunk
s8.append(0x80 | (130 - 3))
s8 += struct.pack(">H", 32768)              # dist 恰为窗口上限
check("lz_dist_max", arch(t8, codec=1, comp=bytes(s8)), None)
s9 = bytearray(s8)
s9[-2:] = struct.pack(">H", 32769)          # 超窗口
check("lz_dist_over", arch(t8, codec=1, comp=bytes(s9)), "BAD_BITSTREAM")

print("edge checks done, failures =", len(fails))
for f in fails[:20]:
    print(f)
sys.exit(1 if fails else 0)
