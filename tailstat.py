import argparse, ctypes as c, json, os, random, resource, struct, sys, tempfile, time
from array import array
from pathlib import Path
FIELDS = "q_low median q_high trimmed_mean winsor_std lower_cvar upper_cvar winsor_skew winsor_excess".split()

class Result(c.Structure):
    _fields_ = [("n", c.c_uint64), ("positive", c.c_uint64)]
    _fields_ += [(name, c.c_double) for name in FIELDS] + [("has_shape", c.c_int)]

def _audit(data, alpha, shard):
    if type(shard) is not int or not 0 < shard <= c.c_size_t(-1).value:
        raise ValueError("invalid shard size")
    suffix = "dylib" if sys.platform == "darwin" else "so"
    lib = c.CDLL(str(Path(__file__).with_name(f"libtailcore.{suffix}").resolve()))
    result = Result()
    options = (c.c_double(alpha), c.c_size_t(shard), c.byref(result))
    if isinstance(data, bytes):
        status = lib.tail_audit_file(data, *options)
    else:
        if len(data) % 2:
            raise ValueError("expected value/weight pairs")
        rows = (c.c_double * len(data)).from_buffer(data)
        status = lib.tail_audit_buffer(rows, c.c_size_t(len(data) // 2), *options)
    if status == -3:
        raise OSError("cannot read observations")
    if status:
        raise ValueError("invalid observations")
    return dict(ok=True, n=result.n, positive=result.positive, **{
        field: getattr(result, field) if result.has_shape or field not in FIELDS[-2:] else None for field in FIELDS
    })

def audit(flat_rows, *, alpha=0.1, shard_rows=4096):
    return _audit(array("d", flat_rows), alpha, shard_rows)

def audit_file(path, *, alpha=0.1, shard_rows=4096):
    return _audit(os.fsencode(path), alpha, shard_rows)

def generate(path, rows=500000, seed=105):
    if rows <= 0:
        raise ValueError("rows must be positive")
    rng = random.Random(seed)
    with open(path, "wb") as file:
        file.write(struct.pack("<8sQQ", b"TAIL01", rows, 0))
        for i in range(rows):
            unit = rng.random()
            value = unit * 28 - 7 if i % 5 == 0 else unit * 9 - 3
            file.write(struct.pack("<dd", value, 0.25 + (i % 23) / 8 if i % 37 else 0))

def bench(rows=500000, seed=105, *, alpha=0.1, shard_rows=4096, tmp_dir=None):
    with tempfile.TemporaryDirectory(dir=tmp_dir) as folder:
        path = Path(folder) / "observations.bin"
        generate(path, rows, seed)
        start = time.perf_counter()
        report = audit_file(path, alpha=alpha, shard_rows=shard_rows)
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return dict(report, seconds=time.perf_counter() - start, rss_bytes=rss * (1 if sys.platform == "darwin" else 1024))
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("gen", "audit", "bench"))
    parser.add_argument("path", nargs="?")
    parser.add_argument("--rows", type=int, default=500000)
    parser.add_argument("--seed", type=int, default=105)
    parser.add_argument("--alpha", type=float, default=0.1)
    parser.add_argument("--shard-rows", type=int, default=4096)
    args = parser.parse_args()
    try:
        if args.command == "gen":
            generate(args.path, args.rows, args.seed)
            report = dict(ok=True, rows=args.rows, path=args.path)
        elif args.command == "bench":
            report = bench(args.rows, args.seed, alpha=args.alpha, shard_rows=args.shard_rows)
        else:
            report = audit_file(args.path, alpha=args.alpha, shard_rows=args.shard_rows)
        print(json.dumps(report, allow_nan=False))
    except (TypeError, ValueError, OSError) as error:
        print(json.dumps(dict(ok=False, error=str(error))))
        sys.exit(1)
