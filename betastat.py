"""Weighted portfolio beta and tracking statistics."""

import argparse
from array import array
import ctypes
import json
import os
from pathlib import Path
import resource
import struct
import sys
import time

HEADER = struct.Struct("<8sQQ")
FLOAT_ROW = struct.Struct("<ddd")
COUNT_ROW = struct.Struct("<ddQ")
MAGIC = b"BETA01\0\0"


class _Result(ctypes.Structure):
    _fields_ = [
        ("n", ctypes.c_uint64),
        ("positive", ctypes.c_uint64),
        ("flags", ctypes.c_uint32),
        ("beta", ctypes.c_double),
        ("alpha", ctypes.c_double),
        ("tracking_error", ctypes.c_double),
        ("info_ratio", ctypes.c_double),
        ("downside_beta", ctypes.c_double),
    ]


_lib = ctypes.CDLL(str(Path(__file__).resolve().with_name(
    "libbeta.dylib" if sys.platform == "darwin" else "libbeta.so"
)))
_lib.beta_flat.argtypes = [
    ctypes.POINTER(ctypes.c_double), ctypes.c_size_t, ctypes.c_size_t,
    ctypes.POINTER(_Result),
]
_lib.beta_file.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(_Result)]
_lib.beta_flat.restype = _lib.beta_file.restype = ctypes.c_int


def _report(status, result):
    if status == 2:
        raise OSError("unable to read input file")
    if status == 3:
        raise ValueError("statistic outside binary64 range")
    if status:
        raise ValueError("invalid input")
    return {
        "ok": True,
        "n": result.n,
        "positive": result.positive,
        "beta": result.beta if result.flags & 1 else None,
        "alpha": result.alpha if result.flags & 1 else None,
        "tracking_error": result.tracking_error,
        "info_ratio": result.info_ratio if result.flags & 2 else None,
        "downside_beta": result.downside_beta if result.flags & 4 else None,
    }


def _check_shard_rows(shard_rows):
    if type(shard_rows) is not int or shard_rows < 1:
        raise ValueError("invalid shard_rows")
    return shard_rows


def _coerce_rows(rows):
    if isinstance(rows, array) and rows.typecode == "d":
        return rows
    if isinstance(rows, (str, bytes, bytearray, bool)):
        raise ValueError("invalid input")
    try:
        iterator = iter(rows)
    except TypeError:
        raise ValueError("invalid input") from None
    values = array("d")
    for item in iterator:
        if type(item) is bool or not isinstance(item, (int, float)):
            raise ValueError("invalid input field")
        try:
            values.append(float(item))
        except OverflowError:
            raise ValueError("input field outside binary64 range") from None
        except TypeError:
            raise ValueError("invalid input field") from None
    return values


def audit(rows, *, shard_rows=4096):
    shard_rows = _check_shard_rows(shard_rows)
    values = _coerce_rows(rows)
    if not values or len(values) % 3:
        raise ValueError("invalid input")
    buffer = (ctypes.c_double * len(values)).from_buffer(values)
    result = _Result()
    status = _lib.beta_flat(buffer, len(values) // 3, shard_rows, ctypes.byref(result))
    return _report(status, result)


def audit_file(path, *, shard_rows=4096):
    shard_rows = _check_shard_rows(shard_rows)
    if not isinstance(path, (str, bytes, os.PathLike)):
        raise ValueError("invalid path")
    result = _Result()
    status = _lib.beta_file(os.fsencode(path), shard_rows, ctypes.byref(result))
    return _report(status, result)


def generate(path, count, layout=0):
    if type(count) is not int or not 1 <= count < 2**64 or type(layout) is not int or layout not in (0, 1):
        raise ValueError("invalid row count or layout")
    record = COUNT_ROW if layout else FLOAT_ROW
    state = 136
    with open(path, "wb") as stream:
        stream.write(HEADER.pack(MAGIC, count, layout))
        for _ in range(count):
            state = (1664525 * state + 1013904223) & 0xffffffff
            bench = ((state & 4095) - 2048) / 512
            port = bench + (bench / 4 if bench < 0 else -bench / 8)
            port += ((state >> 16) & 255) / 1024
            weight = 1 + ((state >> 24) & 15)
            stream.write(record.pack(bench, port, weight if layout else weight / 8))


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    gen = commands.add_parser("gen")
    gen.add_argument("path")
    gen.add_argument("--rows", type=int, default=500_000)
    gen.add_argument("--layout", type=int, choices=(0, 1), default=0)
    for name in ("audit", "bench"):
        command = commands.add_parser(name)
        command.add_argument("path")
        command.add_argument("--shard-rows", type=int, default=4096)
    args = parser.parse_args()
    try:
        if args.command == "gen":
            generate(args.path, args.rows, args.layout)
            result = {"ok": True, "n": args.rows}
        else:
            start = time.perf_counter()
            result = audit_file(args.path, shard_rows=args.shard_rows)
            if args.command == "bench":
                elapsed = time.perf_counter() - start
                peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                result.update(seconds=elapsed, rss_bytes=peak if sys.platform == "darwin" else peak * 1024)
        print(json.dumps(result, allow_nan=False))
        return 0
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
