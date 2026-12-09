import argparse
from array import array
import ctypes as C
import json
import math
import mmap
from pathlib import Path
import resource
import struct
import sys
import time

HEADER = struct.Struct("<8sQQ")
ROW = struct.Struct("<ddq")
MAGIC = b"WASS01\0\0"

class Report(C.Structure):
    _fields_ = [("n", C.c_uint64), ("positive", C.c_uint64 * 2)] + [
        (name, C.c_double) for name in ("w1", "w2", "ks", "shift_ratio")
    ]

name = "libwass.dylib" if sys.platform == "darwin" else "libwass.so"
_lib = C.CDLL(str(Path(__file__).resolve().with_name(name)))
native = _lib.wass_flat
native.argtypes = [C.POINTER(C.c_double), C.c_size_t, C.c_size_t, C.POINTER(Report)]
native.restype = C.c_int
packed_native = _lib.wass_packed
packed_native.argtypes = [C.c_void_p, C.c_size_t, C.c_int, C.POINTER(Report)]
packed_native.restype = C.c_int

def _decode(report):
    return dict(ok=True, n=report.n, positive=list(report.positive),
                w1=report.w1, w2=report.w2, ks=report.ks,
                shift_ratio=None if math.isnan(report.shift_ratio) else report.shift_ratio)

def audit(flat_rows, *, shard_rows=4096):
    if isinstance(shard_rows, bool) or not isinstance(shard_rows, int) or shard_rows < 1:
        raise ValueError("invalid shard size")
    # 布尔值不是数值；数字文本等非数值交由 array 拒绝。
    cleaned = []
    try:
        for value in flat_rows:
            if isinstance(value, bool):
                raise ValueError("invalid rows")
            cleaned.append(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError("invalid rows") from exc
    try:
        rows = array("d", cleaned)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError("invalid rows") from exc
    if not rows or len(rows) % 3:
        raise ValueError("incomplete rows")
    report = Report()
    native_rows = (C.c_double * len(rows)).from_buffer(rows)
    if native(native_rows, len(rows)//3, min(shard_rows, len(rows)), C.byref(report)):
        raise ValueError("invalid observations")
    return _decode(report)

def audit_file(path, *, shard_rows=4096):
    if isinstance(shard_rows, bool) or not isinstance(shard_rows, int) or shard_rows < 1:
        raise ValueError("invalid shard size")
    file_path = Path(path)
    size = file_path.stat().st_size
    if size < HEADER.size:
        raise ValueError("missing header")
    with open(file_path, "rb") as fh:
        # 私有写时复制映射：映射页由页缓存支撑、不计入堆驻留峰值，
        # 同时提供可写缓冲以便 ctypes 零拷贝取址，避免读入整份 12MB 副本。
        mapping = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_COPY)
        magic = n = layout = None
        try:
            magic, n, layout = HEADER.unpack_from(mapping, 0)
            if magic != MAGIC or layout not in (0, 1) or size != HEADER.size + 24 * n:
                raise ValueError("invalid header")

            # 小端宿主上零拷贝直达原生引擎。
            if sys.byteorder == "little":
                report = Report()
                holder = (C.c_char * 1).from_buffer(mapping)
                body = C.c_void_p(C.addressof(holder) + HEADER.size)
                rc = packed_native(body, n, layout, C.byref(report))
                del holder, body  # 先撤销缓冲导出，才能关闭映射
                if rc:
                    raise ValueError("invalid observations")
                decoded = _decode(report)
            else:
                decoded = None
        finally:
            mapping.close()

    if sys.byteorder == "little":
        return decoded

    # 大端宿主回退：逐行展开后按分片口径核算。
    with open(file_path, "rb") as fh:
        data = fh.read()
    rows = (ROW if layout == 0 else struct.Struct("<ddd")).iter_unpack(
        memoryview(data)[HEADER.size:])
    return audit((item for row in rows for item in row), shard_rows=shard_rows)

def generate(path, count):
    if count < 2:
        raise ValueError("at least two observations are required")
    with open(path, "wb") as file:
        file.write(HEADER.pack(MAGIC, count, 0))
        state = 118
        for i in range(count):
            state = (1664525 * state + 1013904223) & 0xffffffff
            group = i & 1
            x = ((state >> 9) - (1 << 22)) / 1024 + group * 1.75
            file.write(ROW.pack(x, (1 + (state >> 25) % 23) / 8, group))

def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("gen")
    create.add_argument("path")
    create.add_argument("--rows", type=int, default=500_000)
    for command in ("audit", "bench"):
        inspect = commands.add_parser(command)
        inspect.add_argument("path")
        inspect.add_argument("--shard-rows", type=int, default=4096)
    args = parser.parse_args()
    try:
        if args.command == "gen":
            generate(args.path, args.rows)
            result = dict(ok=True, n=args.rows)
        else:
            start = time.perf_counter()
            result = audit_file(args.path, shard_rows=args.shard_rows)
            if args.command == "bench":
                peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                result.update(seconds=time.perf_counter() - start,
                              rss_bytes=peak if sys.platform == "darwin" else peak*1024)
        print(json.dumps(result, allow_nan=False))
        return 0
    except (ValueError, OSError) as exc:
        print(json.dumps(dict(ok=False, error=str(exc))))
        return 1

if __name__ == "__main__":
    sys.exit(main())
