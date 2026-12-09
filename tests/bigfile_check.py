import json
import os
import resource
import struct
import subprocess
import sys
from pathlib import Path

_TMP = Path(__file__).resolve().parent.parent / ".tmp" / "pytmp"
_TMP.mkdir(parents=True, exist_ok=True)
os.environ["TMPDIR"] = str(_TMP)
ROOT = Path(__file__).resolve().parent.parent
BIN = str(ROOT / "tlsrec")

# 生成约 40 MiB 的多连接交错流文件 (大于 32 MiB 目标), 写到磁盘而非内存驻留
path = _TMP / "bigsession.bin"
TARGET = 40 * 1024 * 1024
written = 0
cid = 0
with open(path, "wb") as f:
    while written < TARGET:
        body_len = 8192
        rec = struct.pack(">BHH", 23, 0x0303, body_len) + bytes(
            (i * 7 + cid) & 0xff for i in range(body_len))
        # 每条记录拆 2 个外层帧
        cut = 123
        f.write(struct.pack(">2sBBHH", b"TL", 0, 0, cid, cut))
        f.write(rec[:cut])
        f.write(struct.pack(">2sBBHH", b"TL", 0, 0, cid, len(rec) - cut))
        f.write(rec[cut:])
        written += len(rec) + 16
        cid = (cid + 1) % 16
    for c in range(16):
        f.write(struct.pack(">2sBBHH", b"TL", 1, 0, c, 0))

size = path.stat().st_size
peak = 0
for args in ([], ["--chunk-size", "1"], ["--rand-chunk", "77", "37"]):
    before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    r = subprocess.run([BIN, "parse", str(path)] + args,
                       capture_output=True, text=True)
    after = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    peak = max(peak, after)
    if r.returncode != 0 or r.stderr:
        print("FAIL run", args, r.returncode, r.stderr[:200])
        sys.exit(1)
    evs = r.stdout.splitlines()
    if not evs[-1].endswith('"fin"}'):
        print("FAIL missing fin", args)
        sys.exit(1)
    if args == []:
        base_out = r.stdout
    elif r.stdout != base_out:
        print("FAIL invariance", args)
        sys.exit(1)

peak_mib = peak / (1024.0 * 1024.0)
print("file_mib=%.2f peak_rss_mib=%.3f events=%d invariance=OK"
      % (size / 1048576.0, peak_mib, len(base_out.splitlines())))
print("BIGFILE", "OK" if peak_mib <= 16.0 else "FAIL")
sys.exit(0 if peak_mib <= 16.0 else 1)
