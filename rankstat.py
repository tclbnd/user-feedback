import argparse
import ctypes as C
import json
from random import Random
from resource import getrusage, RUSAGE_SELF
import struct
import sys
import tempfile
import time
from array import array
from pathlib import Path

MAGIC = b"RANK01\0\0"
HEADER = struct.Struct("<8sQQ")

class Result(C.Structure):
    _fields_ = [("n", C.c_uint64), ("positive", C.c_uint64)] + [(k, C.c_double) for k in
        ("rank_mean_x", "rank_mean_y", "rank_variance_x", "rank_variance_y", "median_delta", "rho_s", "rank_variance_ratio")]
    _fields_ += [("has_rho", C.c_int), ("has_ratio", C.c_int)]

def _audit(entry, params, shard_rows):
    if type(shard_rows) is not int or shard_rows <= 0: raise ValueError("invalid shard_rows")
    result = Result()
    native = C.CDLL(str(Path(__file__).resolve().with_name("librankcore.so")))
    status = getattr(native, entry)(*params, C.c_size_t(min(shard_rows, sys.maxsize)), C.byref(result))
    if status == 2: raise OSError("cannot read input file")
    if status == 3: raise MemoryError("cannot allocate rank workspace")
    if status == 4: raise ValueError("median delta outside finite double range")
    if status: raise ValueError("invalid input")
    output = {key: getattr(result, key) for key, _ in Result._fields_[:-2]}
    output.update(ok=True, rho_s=result.rho_s if result.has_rho else None,
                  rank_variance_ratio=result.rank_variance_ratio if result.has_ratio else None)
    return output

def audit(flat_rows, *, shard_rows=4096):
    rows = array("d", flat_rows)
    if len(rows) % 3: raise ValueError("expected complete triples")
    return _audit("rank_audit_buffer", (C.c_void_p(rows.buffer_info()[0]), C.c_size_t(len(rows) // 3)), shard_rows)

def audit_file(path, *, shard_rows=4096):
    return _audit("rank_audit_file", (bytes(Path(path)),), shard_rows)

def generate(path, rows=500_000, seed=108):
    rng = Random(seed)
    with open(path, "wb") as output:
        output.write(HEADER.pack(MAGIC, rows, 0))
        for i in range(rows):
            output.write(struct.pack("<ddd", rng.random(), rng.random(), 1 + i % 5))

def bench(rows=500_000, seed=108):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder, "scores.bin")
        generate(path, rows, seed)
        start = time.perf_counter()
        result = audit_file(path)
        rss = getrusage(RUSAGE_SELF).ru_maxrss
        return dict(result, seconds=time.perf_counter() - start,
                    rss_bytes=rss * (1 if sys.platform == "darwin" else 1024))

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("gen", "audit", "bench"))
    parser.add_argument("path", nargs="?")
    for option, default in (("rows", 500_000), ("seed", 108), ("shard-rows", 4096)):
        parser.add_argument("--" + option, type=int, default=default)
    args = parser.parse_args()
    try:
        if args.command == "gen":
            generate(args.path, args.rows, args.seed)
            output = dict(ok=True, rows=args.rows)
        elif args.command == "audit": output = audit_file(args.path, shard_rows=args.shard_rows)
        else: output = bench(args.rows, args.seed)
        print(json.dumps(output, allow_nan=False))
    except (TypeError, ValueError, OSError, struct.error) as exc:
        print(json.dumps(dict(ok=False, error=str(exc))))
        sys.exit(1)
