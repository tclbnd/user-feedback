"""Command line and Python interfaces for weighted smoothers."""
import argparse
from array import array
import ctypes as C
import json
import math
from pathlib import Path
import struct
import sys

HEADER = struct.Struct("<8sQQ")
MAGIC = b"LREG01\0\0"
FIELDS = ("bandwidth edf_nw edf_ll rdf_nw rdf_ll residual_nw residual_ll "
          "r2_nw r2_ll adjusted_nw adjusted_ll loo_residual loo_r2").split()


class Result(C.Structure):
    _fields_ = [("n", C.c_uint64), ("positive", C.c_uint64)] + [
        (name, C.c_double) for name in FIELDS
    ] + [("grid", (C.c_double * 3) * 256)]


LIB = C.CDLL(str(Path(__file__).resolve().with_name(
    "liblocreg.dylib" if sys.platform == "darwin" else "liblocreg.so"
)))
LIB.locreg_audit.argtypes = [C.POINTER(C.c_double), C.c_size_t, C.c_double,
                            C.c_size_t, C.c_size_t, C.POINTER(Result)]


def finite(value):
    return value if math.isfinite(value) else None


def audit(flat_rows, *, bandwidth=None, grid_points=64, shard_rows=4096):
    if bandwidth is not None and (not math.isfinite(bandwidth) or bandwidth <= 0):
        raise ValueError("bandwidth must be finite and positive")
    if type(grid_points) is not int or not 2 <= grid_points <= 256:
        raise ValueError("invalid grid size")
    if type(shard_rows) is not int or not 0 < shard_rows <= sys.maxsize:
        raise ValueError("invalid shard size")
    rows = flat_rows if isinstance(flat_rows, array) and flat_rows.typecode == "d" else array("d", flat_rows)
    if not rows or len(rows) % 3:
        raise ValueError("expected x, y and weight triples")
    buffer = (C.c_double * len(rows)).from_buffer(rows)
    out = Result()
    if LIB.locreg_audit(buffer, len(rows)//3, bandwidth or 0, grid_points, shard_rows, C.byref(out)):
        raise ValueError("invalid observations")
    return dict(ok=True, n=out.n, positive=out.positive,
                grid=[[finite(v) for v in point] for point in out.grid[:grid_points]],
                **{key: finite(getattr(out, key)) for key in FIELDS})


def audit_file(path, **options):
    with open(path, "rb") as source:
        head = source.read(HEADER.size)
        if len(head) != HEADER.size:
            raise ValueError("short header")
        magic, count, reserved = HEADER.unpack(head)
        if magic != MAGIC or not count or reserved:
            raise ValueError("invalid header")
        rows = array("d")
        rows.frombytes(source.read())
    if len(rows) != count * 3:
        raise ValueError("row count mismatch")
    if sys.byteorder != "little":
        rows.byteswap()
    return audit(rows, **options)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["audit"])
    parser.add_argument("path")
    parser.add_argument("--bandwidth", type=float)
    parser.add_argument("--grid-points", type=int, default=64)
    parser.add_argument("--shard-rows", type=int, default=4096)
    args = vars(parser.parse_args())
    args.pop("command")
    try:
        print(json.dumps(audit_file(**args), allow_nan=False))
    except (ValueError, OSError) as error:
        print(json.dumps(dict(ok=False, error=str(error))))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
