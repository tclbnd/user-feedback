"""Weighted 1D Gaussian KDE, adaptive bandwidth, and differential entropy CLI & API."""
import argparse
from array import array
import ctypes
import json
import math
import os
from pathlib import Path
import random
import resource
import struct
import sys
import time

MAGIC = b"KDEST01\x00"
HEADER_FMT = "<8sQQ"
HEADER_SIZE = struct.calcsize(HEADER_FMT)
MIN_GRID = 8
MAX_GRID = 256

# Native return codes (mirror src/kde.c).
_RC_OK = 0
_RC_ARG = -1
_RC_MEM = -2
_RC_IO = -3
_RC_RANGE = -4


class _KdeResult(ctypes.Structure):
    _fields_ = [
        ("n", ctypes.c_uint64),
        ("positive", ctypes.c_uint64),
        ("n_eff", ctypes.c_double),
        ("mean", ctypes.c_double),
        ("std", ctypes.c_double),
        ("iqr", ctypes.c_double),
        ("bandwidth", ctypes.c_double),
        ("grid_mass", ctypes.c_double),
        ("roughness", ctypes.c_double),
        ("has_entropies", ctypes.c_int),
        ("differential_entropy", ctypes.c_double),
        ("renyi2_entropy", ctypes.c_double),
        ("mode_z", ctypes.c_double),
        ("peak_scaled_density", ctypes.c_double),
    ]


def _load_library():
    base = Path(__file__).resolve().parent
    last_err = None
    for name in ("libkdecore.dylib", "libkdecore.so"):
        candidate = base / name
        if candidate.exists():
            try:
                lib = ctypes.CDLL(str(candidate))
                lib.kde_audit_buffer.restype = ctypes.c_int
                lib.kde_audit_buffer.argtypes = [
                    ctypes.POINTER(ctypes.c_double), ctypes.c_size_t,
                    ctypes.c_size_t, ctypes.c_double, ctypes.POINTER(_KdeResult),
                ]
                lib.kde_audit_file.restype = ctypes.c_int
                lib.kde_audit_file.argtypes = [
                    ctypes.c_char_p, ctypes.c_size_t, ctypes.c_double,
                    ctypes.POINTER(_KdeResult),
                ]
                return lib
            except OSError as exc:
                last_err = exc
    raise OSError("native library libkdecore not found; run `make` first") from last_err


_LIB = None


def _lib():
    global _LIB
    if _LIB is None:
        _LIB = _load_library()
    return _LIB


def _validate_params(grid_size, bw_scale, shard_rows):
    if not isinstance(grid_size, int) or isinstance(grid_size, bool) or not (MIN_GRID <= grid_size <= MAX_GRID):
        raise ValueError("invalid grid_size")
    if isinstance(bw_scale, bool) or not isinstance(bw_scale, (int, float)) \
            or not math.isfinite(bw_scale) or not (0.1 <= bw_scale <= 10.0):
        raise ValueError("invalid bw_scale")
    if not isinstance(shard_rows, int) or isinstance(shard_rows, bool) or shard_rows <= 0:
        raise ValueError("invalid shard_rows")


def _as_double_array(flat_rows):
    if isinstance(flat_rows, array) and flat_rows.typecode == "d":
        buf = flat_rows
    else:
        try:
            buf = array("d", flat_rows)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("flat_rows must contain float64 (value, weight) pairs") from exc
    if len(buf) == 0 or len(buf) % 2 != 0:
        raise ValueError("length must be positive even")
    return buf


def _raise_for_rc(rc):
    if rc == _RC_OK:
        return
    if rc == _RC_MEM:
        raise MemoryError("insufficient memory for density audit")
    if rc == _RC_IO:
        raise OSError("failed to read input file")
    if rc == _RC_RANGE:
        raise ValueError("result outside finite float64 range")
    raise ValueError("invalid input")


def _result_to_dict(res):
    if res.has_entropies:
        entropy = res.differential_entropy
        renyi2 = res.renyi2_entropy
        mode_z = res.mode_z
    else:
        entropy = renyi2 = mode_z = None
    return {
        "ok": True,
        "n": res.n,
        "positive": res.positive,
        "n_eff": res.n_eff,
        "mean": res.mean,
        "std": res.std,
        "iqr": res.iqr,
        "bandwidth": res.bandwidth,
        "grid_mass": res.grid_mass,
        "roughness": res.roughness,
        "differential_entropy": entropy,
        "renyi2_entropy": renyi2,
        "mode_z": mode_z,
        "peak_scaled_density": res.peak_scaled_density,
    }


def _rss_bytes():
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


def generate(path, rows=500000, seed=58, offset=0.0, scale=1.0, weight_scale=1.0):
    rng = random.Random(seed)
    buf = array("d")
    for i in range(rows):
        x = (rng.gauss(-1.5, 0.8) if (i % 3 != 0) else rng.gauss(2.2, 1.1)) * scale + offset
        w = 0.0 if (i % 29 == 0) else (0.5 + (i % 7) * 0.25) * weight_scale
        buf.append(x)
        buf.append(w)
    out = Path(path)
    with out.open("wb") as fh:
        fh.write(struct.pack(HEADER_FMT, MAGIC, rows, 0))
        buf.tofile(fh)
    return out


def audit(flat_rows, *, grid_size=64, bw_scale=1.0, shard_rows=4096):
    _validate_params(grid_size, bw_scale, shard_rows)
    buf = _as_double_array(flat_rows)
    n = len(buf) // 2

    res = _KdeResult()
    ptr = (ctypes.c_double * len(buf)).from_buffer(buf)
    rc = _lib().kde_audit_buffer(
        ptr, ctypes.c_size_t(n), ctypes.c_size_t(grid_size),
        ctypes.c_double(float(bw_scale)), ctypes.byref(res),
    )
    _raise_for_rc(rc)
    return _result_to_dict(res)


def audit_file(path, *, grid_size=64, bw_scale=1.0, shard_rows=4096):
    _validate_params(grid_size, bw_scale, shard_rows)
    res = _KdeResult()
    rc = _lib().kde_audit_file(
        os.fsencode(path), ctypes.c_size_t(grid_size),
        ctypes.c_double(float(bw_scale)), ctypes.byref(res),
    )
    _raise_for_rc(rc)
    return _result_to_dict(res)


def bench(rows=500000, grid_size=64, seed=58):
    tmp_dir = Path(".tmp")
    tmp_dir.mkdir(exist_ok=True)
    data_path = tmp_dir / "bench_kde.bin"
    generate(data_path, rows=rows, seed=seed)
    t0 = time.perf_counter()
    res = audit_file(data_path, grid_size=grid_size)
    elapsed = time.perf_counter() - t0
    res["seconds"] = elapsed
    res["rss_bytes"] = _rss_bytes()
    return res


def main(argv=None):
    parser = argparse.ArgumentParser(prog="kdestat.py")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("gen")
    p_gen.add_argument("path")
    p_gen.add_argument("--rows", type=int, default=500000)
    p_gen.add_argument("--seed", type=int, default=58)
    p_gen.add_argument("--offset", type=float, default=0.0)
    p_gen.add_argument("--scale", type=float, default=1.0)
    p_gen.add_argument("--weight-scale", type=float, default=1.0)

    p_aud = sub.add_parser("audit")
    p_aud.add_argument("path")
    p_aud.add_argument("--grid-size", type=int, default=64)
    p_aud.add_argument("--bw-scale", type=float, default=1.0)
    p_aud.add_argument("--shard-rows", type=int, default=4096)

    p_bench = sub.add_parser("bench")
    p_bench.add_argument("--rows", type=int, default=500000)
    p_bench.add_argument("--grid-size", type=int, default=64)
    p_bench.add_argument("--seed", type=int, default=58)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "gen":
            generate(args.path, rows=args.rows, seed=args.seed,
                     offset=args.offset, scale=args.scale, weight_scale=args.weight_scale)
            print(json.dumps({"ok": True, "path": args.path, "rows": args.rows}))
        elif args.cmd == "audit":
            out = audit_file(args.path, grid_size=args.grid_size,
                             bw_scale=args.bw_scale, shard_rows=args.shard_rows)
            print(json.dumps(out, allow_nan=False))
        elif args.cmd == "bench":
            out = bench(rows=args.rows, grid_size=args.grid_size, seed=args.seed)
            print(json.dumps(out, allow_nan=False))
    except (ValueError, OSError, MemoryError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
