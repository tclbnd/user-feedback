import argparse
from array import array
import ctypes as C
import json
import math
from pathlib import Path
import resource
import struct
import sys
import time

HEADER = struct.Struct("<8sQQ")
ROW = struct.Struct("<ddq")
MAGIC = b"RANK01\0\0"

class Report(C.Structure):
    _fields_ = [("n", C.c_uint64), ("positive", C.c_uint64 * 2)] + [
        (name, C.c_double) for name in ("auc", "cliff_delta", "median_diff", "rank_dev")
    ]

name = "librankshift.dylib" if sys.platform == "darwin" else "librankshift.so"
native = C.CDLL(str(Path(__file__).resolve().with_name(name))).rank_flat
native.argtypes = [C.POINTER(C.c_double), C.c_size_t, C.c_size_t, C.POINTER(Report)]
native.restype = C.c_int

def compare(flat_rows, *, shard_rows=4096):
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
        raise ValueError("invalid readings")
    return dict(ok=True, n=report.n, positive=list(report.positive), auc=report.auc,
                cliff_delta=report.cliff_delta, median_diff=report.median_diff,
                rank_dev=None if math.isnan(report.rank_dev) else report.rank_dev)

def compare_file(path, *, shard_rows=4096):
    data = Path(path).read_bytes()
    if len(data) < HEADER.size:
        raise ValueError("missing header")
    magic, n, layout = HEADER.unpack_from(data)
    if magic != MAGIC or layout not in (0, 1) or len(data) != HEADER.size + 24*n:
        raise ValueError("invalid header")
    record = ROW if layout == 0 else struct.Struct("<ddd")
    rows = list(record.iter_unpack(memoryview(data)[24:]))
    return compare([item for row in rows for item in row], shard_rows=shard_rows)

def generate(path, count):
    if count < 2:
        raise ValueError("at least two readings are required")
    with open(path, "wb") as file:
        file.write(HEADER.pack(MAGIC, count, 0))
        state = 124
        for i in range(count):
            state = (1664525 * state + 1013904223) & 0xffffffff
            sample = i & 1
            x = ((state >> 9) - (1 << 22) + 262144 * sample) / 1024
            file.write(ROW.pack(x, (1 + (state >> 25) % 23) / 8, sample))

def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("gen")
    create.add_argument("path")
    create.add_argument("--rows", type=int, default=500_000)
    for command in ("compare", "bench"):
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
            result = compare_file(args.path, shard_rows=args.shard_rows)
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
