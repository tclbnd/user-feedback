"""Command line and contiguous-buffer interface for the regression audit."""
import argparse
import array
import ctypes as C
import json
import math
import os
from pathlib import Path
import resource
import sys
import struct
import tempfile
import time

MAX_FEATURES = 16


class Result(C.Structure):
    _fields_ = [
        ("intercept", C.c_double), ("coefficients", C.c_double * MAX_FEATURES),
        ("df", C.c_double), ("mse", C.c_double), ("press", C.c_double),
        ("gcv", C.c_double), ("positive", C.c_size_t),
    ]


LIB = C.CDLL(str(Path(__file__).with_name("liblregcore.dylib")))
SIZE = C.c_size_t
DOUBLE = C.c_double
DP = C.POINTER(DOUBLE)
RP = C.POINTER(Result)
LIB.lreg_audit.argtypes = [DP, SIZE, SIZE, DOUBLE, SIZE, C.c_int, RP, DP, DP]
LIB.lreg_file.argtypes = [
    C.c_char_p, DOUBLE, SIZE, C.c_int, RP, C.POINTER(SIZE), C.POINTER(SIZE), SIZE, DP, DP
]
LIB.lreg_generate.argtypes = [C.c_char_p, SIZE, SIZE, C.c_uint, DOUBLE]


def check(status):
    if status == 2:
        raise OSError("cannot access regression data")
    if status:
        raise ValueError("invalid rows or settings" if status == 1 else "statistics outside numeric range")


def settings(features, shard_rows, units):
    if not isinstance(shard_rows, int) or not 1 <= shard_rows <= sys.maxsize:
        raise ValueError("shard_rows must be a positive integer")
    if not isinstance(features, int) or not 1 <= features <= MAX_FEATURES:
        raise ValueError("features must be an integer from 1 to 16")
    if units not in ("standardized", "isotropic"):
        raise ValueError("unknown feature units")
    return int(units == "isotropic")


def penalty(value):
    try:
        alpha = float(value)
    except (TypeError, OverflowError) as exc:
        raise ValueError("alpha must be numeric") from exc
    if not 1e-8 <= alpha <= 1e8:
        raise ValueError("alpha must be between 1e-8 and 1e8")
    return alpha


def payload(result, n, p):
    return {
        "n": n, "features": p, "positive": result.positive,
        "intercept": result.intercept,
        "coefficients": list(result.coefficients)[0:p],
        "df": result.df, "mse": result.mse,
        "press": None if math.isnan(result.press) else result.press,
        "gcv": None if math.isnan(result.gcv) else result.gcv,
    }


def audit(flat_rows, features, alpha=0.2, *, shard_rows=4096, units="standardized", rows=False):
    """Each row contains its features, response and weight in that order."""
    isotropic = settings(features, shard_rows, units)
    alpha = penalty(alpha)
    if not isinstance(flat_rows, array.array) or flat_rows.typecode != "d":
        try:
            flat_rows = array.array("d", flat_rows)
        except (TypeError, OverflowError) as exc:
            raise ValueError("rows must contain real numbers") from exc
    stride = features + 2
    address, size = flat_rows.buffer_info()
    if size == 0 or size % stride:
        raise ValueError("rows must be complete and nonempty")
    n = size // stride
    pinned = memoryview(flat_rows)
    result = Result()
    residuals, leverage = ((DOUBLE * n)(), (DOUBLE * n)()) if rows else (None, None)
    try:
        check(LIB.lreg_audit(C.cast(address, DP), n, features, alpha, shard_rows,
                             isotropic, C.byref(result), residuals, leverage))
    finally:
        pinned.release()
    output = payload(result, n, features)
    if rows:
        output.update(residuals=list(residuals), leverage=list(leverage))
    return output


def audit_file(path, alpha=0.2, *, shard_rows=4096, units="standardized", rows=False):
    alpha = penalty(alpha)
    path = os.fspath(path)
    with open(path, "rb") as source:
        header = source.read(24)
        if len(header) != 24:
            raise ValueError("incomplete row header")
        magic, n, p = struct.unpack("<8sQQ", header)
        if magic != b"LRGST01\0" or not 1 <= p <= MAX_FEATURES or not n:
            raise ValueError("invalid row header")
        width = p + 2
        if os.fstat(source.fileno()).st_size != 24 + n * width * 8:
            raise ValueError("invalid row file size")
    isotropic = settings(p, shard_rows, units)

    result = Result()
    reported_n = C.c_size_t()
    reported_p = C.c_size_t()
    residuals = (DOUBLE * n)() if rows else None
    leverage = (DOUBLE * n)() if rows else None
    status = LIB.lreg_file(
        os.fsencode(path), alpha, shard_rows, isotropic, C.byref(result),
        C.byref(reported_n), C.byref(reported_p), n, residuals, leverage,
    )
    check(status)
    n = reported_n.value
    p = reported_p.value
    output = payload(result, n, p)
    if rows:
        output.update(residuals=list(residuals), leverage=list(leverage))
    return output


def generate(path, n, p, seed, offset):
    settings(p, 1, "standardized")
    if not 1 <= n <= sys.maxsize or not 0 <= seed < 2**32 or not math.isfinite(offset):
        raise ValueError("invalid generation settings")
    check(LIB.lreg_generate(os.fsencode(path), n, p, seed, offset))


def peak_rss():
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss if sys.platform == "darwin" else 1024 * rss


def bench(args):
    with tempfile.TemporaryDirectory(prefix=".lreg-", dir=Path.cwd()) as directory:
        path = Path(directory) / "rows.bin"
        generate(path, args.rows, args.features, args.seed, 0.0)
        start = time.perf_counter()
        result = audit_file(path, args.alpha)
        result["seconds"] = time.perf_counter() - start
    return dict(result, ok=True, rss_bytes=peak_rss())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    gen = commands.add_parser("gen")
    gen.add_argument("path", type=Path)
    gen.add_argument("--offset", type=float, default=0.0)
    run = commands.add_parser("audit")
    run.add_argument("path", type=Path)
    run.add_argument("--include-rows", action="store_true")
    run.add_argument("--shard-rows", type=int, default=4096)
    run.add_argument("--units", choices=("standardized", "isotropic"), default="standardized")
    timing = commands.add_parser("bench")
    for command in (timing, gen):
        command.add_argument("--rows", type=int, default=500000)
        command.add_argument("--features", type=int, default=8)
        command.add_argument("--seed", type=int, default=51)
    for command in (timing, run):
        command.add_argument("--alpha", type=float, default=0.2)
    args = parser.parse_args()
    try:
        if args.command == "gen":
            generate(args.path, args.rows, args.features, args.seed, args.offset)
            output = {"ok": True, "n": args.rows, "features": args.features}
        elif args.command == "audit":
            output = dict(audit_file(args.path, args.alpha, shard_rows=args.shard_rows,
                                     units=args.units, rows=args.include_rows), ok=True)
        else:
            output = bench(args)
    except (ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps(output, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
