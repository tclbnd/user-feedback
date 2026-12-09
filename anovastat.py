"""Weighted stratified variance decomposition and Welch ANOVA audit CLI & API."""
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

MAGIC = b"ANVST01\x00"
HEADER_FMT = "<8sQQ"
HEADER_SIZE = struct.calcsize(HEADER_FMT)
MAX_GROUPS = 4096


class _AnovaResult(ctypes.Structure):
    _fields_ = [
        ("n", ctypes.c_uint64),
        ("positive", ctypes.c_uint64),
        ("active_groups", ctypes.c_uint64),
        ("n_eff", ctypes.c_double),
        ("grand_mean", ctypes.c_double),
        ("var_total", ctypes.c_double),
        ("var_between", ctypes.c_double),
        ("var_within", ctypes.c_double),
        ("eta_sq", ctypes.c_double),
        ("has_f_classic", ctypes.c_int),
        ("f_classic", ctypes.c_double),
        ("has_omega_sq", ctypes.c_int),
        ("omega_sq", ctypes.c_double),
        ("has_welch", ctypes.c_int),
        ("welch_f", ctypes.c_double),
        ("welch_df2", ctypes.c_double),
        ("has_max_g", ctypes.c_int),
        ("max_pairwise_g", ctypes.c_double),
    ]


_ROOT = Path(__file__).resolve().parent
_native_lib = None
_native_load_error = None


def _native_candidates():
    candidates = []
    for name in ("libanovacore.dylib", "libanovacore.so", "libanovacore.dll"):
        path = _ROOT / name
        if path.is_file():
            candidates.append(path)
    for path in sorted(_ROOT.glob("libanovacore.*")):
        if path.is_file() and path not in candidates:
            candidates.append(path)
    return candidates


def _load_native():
    global _native_lib, _native_load_error
    if _native_lib is not None:
        return _native_lib
    if _native_load_error is not None:
        raise _native_load_error

    errors = []
    for path in _native_candidates():
        try:
            lib = ctypes.CDLL(str(path))
            lib.anova_audit_buffer.argtypes = [
                ctypes.POINTER(ctypes.c_double),
                ctypes.c_size_t,
                ctypes.POINTER(_AnovaResult),
            ]
            lib.anova_audit_buffer.restype = ctypes.c_int
            lib.anova_audit_file.argtypes = [
                ctypes.c_char_p,
                ctypes.POINTER(_AnovaResult),
            ]
            lib.anova_audit_file.restype = ctypes.c_int
            _native_lib = lib
            return lib
        except OSError as exc:  # pragma: no cover - platform loader failure
            errors.append(f"{path}: {exc}")

    _native_load_error = RuntimeError(
        "native anovastat core is unavailable; run 'make all' first"
        + (" (" + "; ".join(errors) + ")" if errors else "")
    )
    raise _native_load_error


def _check_native_rc(rc):
    if rc == 0:
        return
    if rc == -3:
        raise OSError("cannot open ANOVA input file")
    if rc == -5:
        raise ValueError("dimension output is outside the float64 finite range")
    if rc == -2:
        raise MemoryError("native ANOVA core allocation failed")
    raise ValueError("invalid ANOVA input or fewer than two active groups")


def _result_to_dict(result):
    return {
        "ok": True,
        "n": int(result.n),
        "positive": int(result.positive),
        "active_groups": int(result.active_groups),
        "n_eff": float(result.n_eff),
        "grand_mean": float(result.grand_mean),
        "var_total": float(result.var_total),
        "var_between": float(result.var_between),
        "var_within": float(result.var_within),
        "eta_sq": float(result.eta_sq),
        "f_classic": float(result.f_classic) if result.has_f_classic else None,
        "omega_sq": float(result.omega_sq) if result.has_omega_sq else None,
        "welch_f": float(result.welch_f) if result.has_welch else None,
        "welch_df2": float(result.welch_df2) if result.has_welch else None,
        "max_pairwise_g": float(result.max_pairwise_g)
        if result.has_max_g
        else None,
    }


def _validate_shard_rows(shard_rows):
    if (
        not isinstance(shard_rows, int)
        or isinstance(shard_rows, bool)
        or shard_rows <= 0
    ):
        raise ValueError("invalid shard_rows")


def _rss_bytes():
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


def generate(path, rows=500000, groups=16, seed=56, offset=0.0, scale=1.0, weight_scale=1.0):
    rng = random.Random(seed)
    buf = array("d")
    g_count = max(2, min(int(groups), MAX_GROUPS))
    for i in range(rows):
        g = i % g_count
        spread = 1.0 + 0.35 * (g % 5)
        y = offset + (10.0 + 2.5 * g + rng.gauss(0.0, spread)) * scale
        w = 0.0 if (i % 29 == 0) else (0.5 + (i % 9) * 0.25) * weight_scale
        buf.append(float(g))
        buf.append(y)
        buf.append(w)
    out = Path(path)
    with out.open("wb") as fh:
        fh.write(struct.pack(HEADER_FMT, MAGIC, rows, 0))
        buf.tofile(fh)
    return out


def audit(flat_rows, *, shard_rows=4096):
    _validate_shard_rows(shard_rows)

    try:
        length = len(flat_rows)
    except TypeError:
        flat_rows = list(flat_rows)
        length = len(flat_rows)

    if length == 0 or length % 3 != 0:
        raise ValueError("flat_rows length must be a positive multiple of 3")
    n = length // 3

    lib = _load_native()
    result = _AnovaResult()

    if isinstance(flat_rows, array):
        if flat_rows.typecode != "d":
            flat_rows = array("d", flat_rows)
            length = len(flat_rows)
            if length % 3 != 0:
                raise ValueError("flat_rows length must be a positive multiple of 3")
        # from_buffer uses the array's existing storage; no 1.5M-float copy.
        c_buffer = (ctypes.c_double * length).from_buffer(flat_rows)
        pointer = ctypes.cast(c_buffer, ctypes.POINTER(ctypes.c_double))
        rc = lib.anova_audit_buffer(pointer, n, ctypes.byref(result))
    else:
        c_buffer = (ctypes.c_double * length)()
        c_buffer[:] = flat_rows
        rc = lib.anova_audit_buffer(
            c_buffer, n, ctypes.byref(result)
        )

    _check_native_rc(rc)
    return _result_to_dict(result)


def audit_file(path, *, shard_rows=4096):
    _validate_shard_rows(shard_rows)
    lib = _load_native()
    result = _AnovaResult()
    path_text = os.fspath(path)
    if isinstance(path_text, bytes):
        path_bytes = path_text
    else:
        path_bytes = path_text.encode("utf-8", "surrogateescape")
    rc = lib.anova_audit_file(path_bytes, ctypes.byref(result))
    _check_native_rc(rc)
    return _result_to_dict(result)


def bench(rows=500000, groups=16, seed=56):
    tmp_dir = Path(".tmp")
    tmp_dir.mkdir(exist_ok=True)
    data_path = tmp_dir / "bench_anova.bin"
    generate(data_path, rows=rows, groups=groups, seed=seed)
    t0 = time.perf_counter()
    res = audit_file(data_path)
    elapsed = time.perf_counter() - t0
    res["seconds"] = elapsed
    res["rss_bytes"] = _rss_bytes()
    return res


def main(argv=None):
    parser = argparse.ArgumentParser(prog="anovastat.py")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("gen")
    p_gen.add_argument("path")
    p_gen.add_argument("--rows", type=int, default=500000)
    p_gen.add_argument("--groups", type=int, default=16)
    p_gen.add_argument("--seed", type=int, default=56)
    p_gen.add_argument("--offset", type=float, default=0.0)
    p_gen.add_argument("--scale", type=float, default=1.0)
    p_gen.add_argument("--weight-scale", type=float, default=1.0)

    p_aud = sub.add_parser("audit")
    p_aud.add_argument("path")
    p_aud.add_argument("--shard-rows", type=int, default=4096)

    p_bench = sub.add_parser("bench")
    p_bench.add_argument("--rows", type=int, default=500000)
    p_bench.add_argument("--groups", type=int, default=16)
    p_bench.add_argument("--seed", type=int, default=56)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "gen":
            generate(args.path, rows=args.rows, groups=args.groups, seed=args.seed,
                     offset=args.offset, scale=args.scale, weight_scale=args.weight_scale)
            print(json.dumps({"ok": True, "path": args.path, "rows": args.rows}))
        elif args.cmd == "audit":
            out = audit_file(args.path, shard_rows=args.shard_rows)
            print(json.dumps(out, allow_nan=False))
        elif args.cmd == "bench":
            out = bench(rows=args.rows, groups=args.groups, seed=args.seed)
            print(json.dumps(out, allow_nan=False))
    except (ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
