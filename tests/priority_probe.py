import json
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = str(ROOT / "msgpackx")
fails = []


def run(blob):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "p.mpk"
        p.write_bytes(blob)
        return subprocess.run([BIN, "decode", str(p)],
                              capture_output=True, text=True)


def hdr(rc, flags=0):
    return b"MPKA01\x00\x00" + struct.pack("<II", rc, flags)


def expect(blob, code=None, ok=False):
    r = run(blob)
    d = json.loads(r.stdout)
    if ok:
        if not d.get("ok"):
            fails.append(("want ok", d))
    elif d.get("error") != code:
        fails.append(("want " + str(code), d))
    if r.stderr.strip():
        fails.append(("stderr", r.stderr[:120]))


# codec0 且 comp_len != raw_len -> BAD_BITSTREAM（即使 CRC 正确）
raw = b"\x01\x02"
r1 = struct.pack("<BBIII", 0, 0, 2, 3, zlib.crc32(raw)) + raw + b"\x00"
expect(hdr(1) + r1, "BAD_BITSTREAM")

# 压缩流残余/输入不足：字面量标记要求 6B 但无后续 -> BAD_BITSTREAM
r2 = struct.pack("<BBIII", 1, 0, 1, 1, zlib.crc32(b"\x41")) + b"\x05"
expect(hdr(1) + r2, "BAD_BITSTREAM")

# LZ 正常输出但 op < raw_len -> BAD_BITSTREAM（CRC 按声明长度构造不到，故隔离 CRC 不现实，
# 这里验证优先级：位流错误先于 CRC）
r3 = struct.pack("<BBIII", 1, 0, 5, 2, 0) + b"\x00\x41"
expect(hdr(1) + r3, "BAD_BITSTREAM")

# 多记录：第二条失败，错误码正确返回
good = struct.pack("<BBIII", 0, 0, 1, 1, zlib.crc32(b"\x01")) + b"\x01"
badcrc = struct.pack("<BBIII", 0, 0, 1, 1, 0) + b"\x01"
expect(hdr(2) + good + badcrc, "BAD_CRC")

# 记录数声明多于实际 -> TRUNCATED
expect(hdr(3) + good, "TRUNCATED")

# flags 非零优先于记录解析
expect(hdr(1, 1) + good, "BAD_HEADER")

# 未知 codec -> BAD_CODEC
unk = struct.pack("<BBIII", 2, 0, 1, 1, 0) + b"\x01"
expect(hdr(1) + unk, "BAD_CODEC")

# 恰好 64MiB 累计：16 条 4MiB 合法 bin（用 LZ 压缩零数据，文件很小）
big = b"\xC6" + struct.pack(">I", 4 * 1024 * 1024 - 5) + b"\x00" * (4 * 1024 * 1024 - 5)


def lz_zeros(target_len):
    # 前 6 字节（bin32 头 5B + 首个 0 种子）逐字面量输出，随后用 dist=1 回溯填充全零
    head = b"\xC6" + struct.pack(">I", 4 * 1024 * 1024 - 5) + b"\x00"
    out = bytearray()
    out.append(5)                       # 6 字面量
    out += head
    rem = target_len - 6
    while rem > 0:
        ml = min(130, rem)
        out.append(0x80 | (ml - 3))
        out += struct.pack(">H", 1)
        rem -= ml
    return bytes(out)


stream = lz_zeros(len(big))
rz = struct.pack("<BBIII", 1, 0, len(big), len(stream), zlib.crc32(big)) + stream
expect(hdr(16) + rz * 16, ok=True)

# 64MiB + 1 条 -> BOMB_LIMIT（末条自身合法）
one = struct.pack("<BBIII", 0, 0, 1, 1, zlib.crc32(b"\x01")) + b"\x01"
expect(hdr(17) + rz * 16 + one, "BOMB_LIMIT")

# comp_len 超 8MiB（在读取负载前拒绝）
rb = struct.pack("<BBIII", 1, 0, 1024, 8 * 1024 * 1024 + 1, 0)
expect(hdr(1) + rb, "BOMB_LIMIT")

print("priority failures =", len(fails))
for f in fails:
    print(f)
