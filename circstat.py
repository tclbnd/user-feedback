import argparse, ctypes as c, json, os, random, resource, struct, sys, tempfile, time
from array import array
from pathlib import Path
FIELDS = "R_bar mean_angle V s_circ R2_bar skewness kurtosis".split()

class Result(c.Structure):
    _fields_ = [("n", c.c_uint64), ("positive", c.c_uint64), ("has_mean", c.c_int)]
    _fields_ += [(name, c.c_double) for name in FIELDS]

def _audit(data, offset, shard):
    if type(shard) is not int or not 0 < shard <= c.c_size_t(-1).value:
        raise ValueError("invalid shard size")
    suffix = "dylib" if sys.platform == "darwin" else "so"
    lib = c.CDLL(str(Path(__file__).with_name(f"libcirccore.{suffix}").resolve()))
    result = Result()
    options = (c.c_double(offset), c.c_size_t(shard), c.byref(result))
    if isinstance(data, bytes):
        status = lib.circ_audit_file(data, *options)
    elif len(data) % 2 == 0:
        rows = (c.c_double * len(data)).from_buffer(data)
        status = lib.circ_audit_buffer(rows, c.c_size_t(len(data) // 2), *options)
    else:
        status = -1
    if status == -3:
        raise OSError("cannot read capture")
    if status:
        raise ValueError("invalid circular data")
    return dict(ok=True, n=result.n, positive=result.positive, **{
        field: getattr(result, field) if result.has_mean or field in ("R_bar", "V", "R2_bar") else None
        for field in FIELDS
    })
def audit(flat_rows, *, period_offset=0.0, shard_rows=4096):
    return _audit(array("d", flat_rows), period_offset, shard_rows)
def audit_file(path, *, period_offset=0.0, shard_rows=4096):
    return _audit(os.fsencode(path), period_offset, shard_rows)
def generate(path, rows=500000, seed=106):
    rng, pack = random.Random(seed), struct.Struct("<dd").pack
    with open(path, "wb") as file:
        file.write(struct.pack("<8sQQ", b"CIRC01", rows, 0))
        for i in range(rows):
            file.write(pack(rng.uniform(-1.45, 1.2) + (2.4 if i % 5 == 0 else 0), (1 + i % 19) / 8 if i % 31 else 0))
    return Path(path)
def bench(rows=500000, seed=106):
    with tempfile.TemporaryDirectory() as folder:
        path = generate(Path(folder) / "directions.bin", rows, seed)
        start = time.perf_counter()
        report = audit_file(path)
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return dict(report, seconds=time.perf_counter() - start, rss_bytes=rss * (1 if sys.platform == "darwin" else 1024))
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("gen", "audit", "bench"))
    parser.add_argument("path", nargs="?")
    parser.add_argument("--rows", type=int, default=500000)
    parser.add_argument("--seed", type=int, default=106)
    parser.add_argument("--period-offset", type=float, default=0.0)
    parser.add_argument("--shard-rows", type=int, default=4096)
    args = parser.parse_args()
    try:
        if args.command == "gen":
            generate(args.path, args.rows, args.seed)
            report = dict(ok=True, n=args.rows)
        elif args.command == "audit":
            report = audit_file(args.path, period_offset=args.period_offset, shard_rows=args.shard_rows)
        else:
            report = bench(args.rows, args.seed)
        print(json.dumps(report, allow_nan=False))
    except (TypeError, ValueError, OSError) as error:
        print(json.dumps(dict(ok=False, error=str(error))))
        sys.exit(1)
