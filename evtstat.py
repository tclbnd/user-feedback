"""Report weighted peak summaries."""
import argparse
from array import array
import ctypes as C
import json
import math
import random
import resource
import struct
import sys
import tempfile
import time
from pathlib import Path

HEADER = struct.Struct("<8sQQ")
MAGIC = b"EVT001\0\0"
FIELDS = "threshold mean_excess excess_ratio hill moment pickands return_level".split()

class Result(C.Structure):
    _fields_ = [("n", C.c_uint64), ("positive", C.c_uint64)] + [(name, C.c_double) for name in FIELDS]

lib = C.CDLL(str(Path(__file__).resolve().with_name("libevtcore.dylib" if sys.platform == "darwin" else "libevtcore.so")))
lib.evt_audit_buffer.argtypes = [C.POINTER(C.c_double), C.c_size_t, C.c_double, C.c_double, C.c_size_t, C.POINTER(Result)]

def _real_parameter(value, name):
    # bool is a subclass of int but is not an accepted numeric parameter.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("invalid %s" % name)
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("invalid %s" % name)
    return value

def _shard_parameter(value):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("invalid shard_rows")
    return value

def audit(flat_rows, *, tail_fraction=0.05, return_period=100.0, shard_rows=4096):
    tail_fraction = _real_parameter(tail_fraction, "tail_fraction")
    return_period = _real_parameter(return_period, "return_period")
    shard_rows = _shard_parameter(shard_rows)
    if not 0.0 < tail_fraction < 1.0:
        raise ValueError("tail_fraction must be finite and strictly between 0 and 1")
    if not return_period > 1.0:
        raise ValueError("return_period must be finite and greater than 1")
    try:
        rows = array('d', flat_rows)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("expected value and weight pairs") from exc
    if not rows or len(rows) % 2:
        raise ValueError("expected a positive even number of value and weight pairs")
    buffer = (C.c_double * len(rows)).from_buffer(rows)
    result = Result()
    if lib.evt_audit_buffer(buffer, len(rows) // 2, tail_fraction, return_period, shard_rows, C.byref(result)):
        raise ValueError("invalid observations or parameters")
    output = {name: getattr(result, name) for name in FIELDS}
    return dict(ok=True, n=result.n, positive=result.positive,
                **{name: value if math.isfinite(value) else None for name, value in output.items()})

def audit_file(path, *, tail_fraction=0.05, return_period=100.0, shard_rows=4096):
    with open(path, "rb") as source:
        header = source.read(HEADER.size)
        if len(header) != HEADER.size:
            raise ValueError("short header")
        magic, n, reserved = HEADER.unpack(header)
        if magic != MAGIC or reserved or not n:
            raise ValueError("invalid header")
        rows = array('d')
        rows.frombytes(source.read())
    if len(rows) != 2 * n:
        raise ValueError("row count mismatch")
    if sys.byteorder != 'little':
        rows.byteswap()
    return audit(rows, tail_fraction=tail_fraction, return_period=return_period, shard_rows=shard_rows)

def generate(path, rows=500000, seed=114):
    rng = random.Random(seed)
    with open(path, "wb") as writer:
        writer.write(HEADER.pack(MAGIC, rows, 0))
        for i in range(rows):
            x = 4 + 3 * math.expm1(-0.27 * math.log1p(-rng.random()))
            writer.write(struct.pack("<dd", int(x) if i % 5 == 0 else x, 0 if i % 29 == 0 else (2 + i % 9) / 8))

def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    gen = commands.add_parser("gen")
    gen.add_argument("path")
    gen.add_argument("--rows", type=int, default=500000)
    gen.add_argument("--seed", type=int, default=114)
    check = commands.add_parser("audit")
    check.add_argument("path")
    check.add_argument("--tail-fraction", type=float, default=0.05)
    check.add_argument("--return-period", type=float, default=100.0)
    check.add_argument("--shard-rows", type=int, default=4096)
    commands.add_parser("bench")
    args = parser.parse_args()
    try:
        if args.command == "gen":
            generate(args.path, args.rows, args.seed)
            result = {"ok": True, "rows": args.rows}
        elif args.command == "audit":
            result = audit_file(args.path, tail_fraction=args.tail_fraction, return_period=args.return_period, shard_rows=args.shard_rows)
        else:
            with tempfile.TemporaryDirectory() as temp:
                filename = Path(temp) / "peaks.bin"
                generate(filename)
                start = time.perf_counter()
                result = audit_file(filename)
                resident = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                result.update(seconds=time.perf_counter() - start, rss_bytes=resident * (1 if sys.platform == "darwin" else 1024))
        print(json.dumps(result, allow_nan=False))
    except (ValueError, OSError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
