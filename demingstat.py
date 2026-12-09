"""Weighted Deming (orthogonal errors-in-variables) regression wrapper."""
from array import array
import argparse
import ctypes
import json
import math
import os
import resource
import struct
import sys
import time

HEADER = struct.Struct("<8sQQ")
FLOAT_ROW = struct.Struct("<ddd")
COUNT_ROW = struct.Struct("<ddQ")
LABEL = b"DEMG01\0\0"
HERE = os.path.dirname(os.path.realpath(__file__))

FIT = 1
LINEAR = 2


class _Report(ctypes.Structure):
    _fields_ = [
        ("n", ctypes.c_uint64), ("positive", ctypes.c_uint64), ("flags", ctypes.c_uint32),
        ("slope", ctypes.c_double), ("intercept", ctypes.c_double),
        ("orth_rmse", ctypes.c_double), ("pearson_r", ctypes.c_double),
        ("var_explained", ctypes.c_double),
    ]


_LIB = ctypes.CDLL(os.path.join(HERE, "libdeming.dylib" if sys.platform == "darwin" else "libdeming.so"))
_LIB.deming_flat.argtypes = [ctypes.POINTER(ctypes.c_double), ctypes.c_size_t, ctypes.c_double, ctypes.c_size_t, ctypes.POINTER(_Report)]
_LIB.deming_flat.restype = ctypes.c_int
_LIB.deming_file.argtypes = [ctypes.c_char_p, ctypes.c_double, ctypes.c_size_t, ctypes.POINTER(_Report)]
_LIB.deming_file.restype = ctypes.c_int


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_ratio(value):
    if not _is_number(value):
        raise ValueError("invalid input")
    ratio = float(value)
    if not math.isfinite(ratio) or ratio <= 0.0:
        raise ValueError("invalid input")
    return ratio


def _check_shard_rows(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("invalid input")
    return value


def _coerce_rows(flat_rows):
    if isinstance(flat_rows, array) and flat_rows.typecode == "d":
        return flat_rows
    arr = array("d")
    try:
        for value in flat_rows:
            if not _is_number(value):
                raise ValueError("invalid input")
            arr.append(value)
    except TypeError:
        raise ValueError("invalid input") from None
    except OverflowError:
        raise ValueError("invalid input") from None
    return arr


def _pack(rc, rep):
    if rc == 2:
        raise OSError("io error")
    if rc == 3:
        raise ValueError("result out of range")
    if rc:
        raise ValueError("invalid input")
    fit = bool(rep.flags & FIT)
    linear = bool(rep.flags & LINEAR)
    return dict(ok=True, n=rep.n, positive=rep.positive,
                slope=rep.slope if fit else None,
                intercept=rep.intercept if fit else None,
                orth_rmse=rep.orth_rmse if fit else None,
                pearson_r=rep.pearson_r if linear else None,
                var_explained=rep.var_explained if fit else None)


def audit(flat_rows, *, variance_ratio=1.0, shard_rows=4096):
    ratio = _check_ratio(variance_ratio)
    shard = _check_shard_rows(shard_rows)
    arr = _coerce_rows(flat_rows)
    if len(arr) % 3:
        raise ValueError("invalid input")
    rep = _Report()
    buf = (ctypes.c_double * len(arr)).from_buffer(arr) if len(arr) else None
    return _pack(_LIB.deming_flat(buf, len(arr) // 3, ratio, shard, ctypes.byref(rep)), rep)


def audit_file(path, *, variance_ratio=1.0, shard_rows=4096):
    ratio = _check_ratio(variance_ratio)
    shard = _check_shard_rows(shard_rows)
    rep = _Report()
    return _pack(_LIB.deming_file(os.fsencode(path), ratio, shard, ctypes.byref(rep)), rep)


def generate(path, count, layout=0):
    rec = FLOAT_ROW if layout == 0 else COUNT_ROW
    with open(path, "wb") as f:
        f.write(HEADER.pack(LABEL, count, layout))
        state = 122
        for _ in range(count):
            state = (1103515245 * state + 12345) & 0x7FFFFFFF
            x = ((state >> 7) % 8192 - 4096) / 1024
            y = 1.75 * x + ((state >> 19) % 2048 - 1024) / 512 - 3
            w = 1 + (state >> 11) % 23 if layout else (1 + (state >> 11) % 23) / 8
            f.write(rec.pack(x, y, w))


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    g = sp.add_parser("gen"); g.add_argument("path"); g.add_argument("--rows", type=int, default=500_000); g.add_argument("--layout", type=int, default=0)
    for nm in ("audit", "bench"):
        p = sp.add_parser(nm); p.add_argument("path"); p.add_argument("--variance-ratio", default="1.0"); p.add_argument("--shard-rows", default="4096")
    a = ap.parse_args()
    try:
        if a.cmd == "gen":
            generate(a.path, a.rows, a.layout); out = {"ok": True, "n": a.rows}
        else:
            t0 = time.perf_counter()
            out = audit_file(a.path, variance_ratio=float(a.variance_ratio), shard_rows=int(a.shard_rows))
            if a.cmd == "bench":
                rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                out.update(seconds=time.perf_counter() - t0, rss_bytes=rss if sys.platform == "darwin" else rss * 1024)
        print(json.dumps(out))
        return 0
    except (ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
