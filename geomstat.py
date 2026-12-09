"""Audit the weighted means and log dispersion of positive readings."""

from array import array
import argparse
import ctypes
import json
import os
from pathlib import Path
import resource
import struct
import sys
import time

HEADER = struct.Struct("<8sQQ")
FLOAT_ROW = struct.Struct("<dd")
COUNT_ROW = struct.Struct("<dQ")
MAGIC = b"GEOM01\0\0"


class _Report(ctypes.Structure):
    _fields_ = [
        ("n", ctypes.c_uint64),
        ("positive", ctypes.c_uint64),
        ("arith_mean", ctypes.c_double),
        ("geom_mean", ctypes.c_double),
        ("harm_mean", ctypes.c_double),
        ("log_sd", ctypes.c_double),
        ("gcv", ctypes.c_double),
    ]


def _load():
    name = "libgeom.dylib" if sys.platform == "darwin" else "libgeom.so"
    lib = ctypes.CDLL(str(Path(__file__).resolve().with_name(name)))
    lib.acc_flat.argtypes = [
        ctypes.POINTER(ctypes.c_double), ctypes.c_size_t, ctypes.c_size_t,
        ctypes.POINTER(_Report),
    ]
    lib.acc_file.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(_Report)]
    lib.acc_flat.restype = lib.acc_file.restype = ctypes.c_int
    return lib


_NATIVE = _load()


def _result(status, report):
    if status == 2:
        raise OSError("unable to read observations")
    if status == 3:
        raise ValueError("ACC_RANGE: statistic exceeds supported range")
    if status:
        raise ValueError("invalid readings, weights, or file format")
    return {"ok": True, **{name: getattr(report, name) for name, _ in report._fields_}}


def audit(flat_rows, *, shard_rows=4096):
    """Accept a flat sequence or iterator of alternating readings and weights."""
    batch = int(shard_rows)
    try:
        if isinstance(flat_rows, array) and flat_rows.typecode == "d":
            buf = flat_rows
        else:
            buf = array("d", flat_rows)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("expected flat pairs of real numbers") from exc
    if not buf or len(buf) % 2:
        raise ValueError("expected non-empty sequence of (x, weight) pairs")
    report = _Report()
    view = (ctypes.c_double * len(buf)).from_buffer(buf)
    status = _NATIVE.acc_flat(view, len(buf) // 2, batch, ctypes.byref(report))
    return _result(status, report)


def audit_file(path, *, shard_rows=4096):
    """Audit a binary file. Its contents must stay fixed until this call returns."""
    batch = int(shard_rows)
    encoded = os.fsencode(path)
    if b"\0" in encoded:
        raise ValueError("invalid path")
    report = _Report()
    status = _NATIVE.acc_file(encoded, batch, ctypes.byref(report))
    return _result(status, report)


def generate(path, count, layout=0):
    """Generate deterministic positive readings for examples and benchmarks."""
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count < 2**64:
        raise ValueError("count must be an integer in [1, 2**64)")
    if isinstance(layout, bool) or not isinstance(layout, int) or layout not in (0, 1):
        raise ValueError("layout must be 0 or 1")
    rec = COUNT_ROW if layout else FLOAT_ROW
    period = []
    for i in range(257):
        x = 0.5 + (i * 61 % 257) / 16
        weight = 1 + i * 17 % 19
        period.append(rec.pack(x, weight if layout else weight / 8))
    data = b"".join(period)
    repeats, remainder = divmod(count, len(period))
    with open(path, "wb") as output:
        output.write(HEADER.pack(MAGIC, count, layout))
        for _ in range(repeats):
            output.write(data)
        output.write(data[:remainder * rec.size])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    generator = sub.add_parser("gen")
    generator.add_argument("path")
    generator.add_argument("--rows", type=int, default=500_000)
    generator.add_argument("--layout", type=int, default=0)
    for name in ("audit", "bench"):
        command = sub.add_parser(name)
        command.add_argument("path")
        command.add_argument("--shard-rows", type=int, default=4096)
    args = parser.parse_args()

    try:
        if args.command == "gen":
            generate(args.path, args.rows, args.layout)
            result = {"ok": True, "n": args.rows}
        else:
            started = time.perf_counter()
            result = audit_file(args.path, shard_rows=args.shard_rows)
            if args.command == "bench":
                elapsed = time.perf_counter() - started
                rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                result.update(seconds=elapsed, rss_bytes=rss if sys.platform == "darwin" else rss * 1024)
        print(json.dumps(result, allow_nan=False))
        return 0
    except (ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
