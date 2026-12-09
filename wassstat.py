import argparse
from array import array
import ctypes as C
import json
import math
import os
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
native = C.CDLL(str(Path(__file__).resolve().with_name(name))).wass_flat
native.argtypes = [C.POINTER(C.c_double), C.c_size_t, C.c_size_t, C.POINTER(Report)]
native.restype = C.c_int

def audit(flat_rows, *, shard_rows=4096):
    if not isinstance(shard_rows, int) or shard_rows < 1:
        raise ValueError("invalid shard size")
    try:
        rows = array("d", flat_rows)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError("invalid rows") from exc
    if not rows or len(rows) % 3:
        raise ValueError("incomplete rows")
    report = Report()
    native_rows = (C.c_double * len(rows)).from_buffer(rows)
    if native(native_rows, len(rows)//3, min(shard_rows, len(rows)), C.byref(report)):
        raise ValueError("invalid observations")
    return dict(ok=True, n=report.n, positive=list(report.positive), w1=report.w1,
                w2=report.w2, ks=report.ks,
                shift_ratio=None if math.isnan(report.shift_ratio) else report.shift_ratio)

def audit_file(path, *, shard_rows=4096):
    data = Path(path).read_bytes()
    if len(data) < HEADER.size:
        raise ValueError("missing header")
    magic, n, layout = HEADER.unpack_from(data)
    if magic != MAGIC or layout not in (0, 1) or len(data) != HEADER.size + 24*n:
        raise ValueError("invalid header")
    rows = (ROW if layout == 0 else struct.Struct("<ddd")).iter_unpack(memoryview(data)[24:])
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
