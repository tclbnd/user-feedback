"""Weighted stratified inequality and decomposable entropy audit CLI & API.

The numerical work is performed by the native core (libineqcore) through
ctypes so that the full 500k-row audit stays within the time and memory
budget while sharing one validated implementation with the native
diagnostics build. Every dimensionless index is evaluated on normalized
weight shares and value ratios, which makes them invariant to uniform
value/weight scaling (at any magnitude), replication and permutation.
"""
import argparse
from array import array
import ctypes
import json
import math
from pathlib import Path
import random
import resource
import struct
import sys
import time

MAGIC = b"INQST01\x00"
HEADER_FMT = "<8sQQ"
HEADER_SIZE = struct.calcsize(HEADER_FMT)
MAX_GROUPS = 4096


class _IneqResult(ctypes.Structure):
    _fields_ = [
        ("n", ctypes.c_uint64),
        ("positive", ctypes.c_uint64),
        ("active_groups", ctypes.c_uint64),
        ("mean", ctypes.c_double),
        ("gini", ctypes.c_double),
        ("theil_t", ctypes.c_double),
        ("theil_t_between", ctypes.c_double),
        ("theil_t_within", ctypes.c_double),
        ("has_theil_l", ctypes.c_int),
        ("theil_l", ctypes.c_double),
        ("theil_l_between", ctypes.c_double),
        ("theil_l_within", ctypes.c_double),
        ("atkinson", ctypes.c_double),
        ("lorenz", ctypes.c_double * 10),
    ]


def _lib_name():
    if sys.platform == "darwin":
        return "libineqcore.dylib"
    if sys.platform.startswith("win"):
        return "ineqcore.dll"
    return "libineqcore.so"


def _load_core():
    lib = ctypes.CDLL(str(Path(__file__).resolve().parent / _lib_name()))
    lib.ineq_audit_buffer.argtypes = [
        ctypes.POINTER(ctypes.c_double), ctypes.c_size_t,
        ctypes.c_double, ctypes.POINTER(_IneqResult),
    ]
    lib.ineq_audit_buffer.restype = ctypes.c_int
    lib.ineq_audit_file.argtypes = [
        ctypes.c_char_p, ctypes.c_double, ctypes.POINTER(_IneqResult),
    ]
    lib.ineq_audit_file.restype = ctypes.c_int
    return lib


_CORE = None


def _core():
    global _CORE
    if _CORE is None:
        _CORE = _load_core()
    return _CORE


def _rss_bytes():
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


def generate(path, rows=500000, groups=16, seed=55, scale=1.0, weight_scale=1.0):
    rng = random.Random(seed)
    buf = array("d")
    g_count = max(1, min(int(groups), MAX_GROUPS))
    for i in range(rows):
        g = float(i % g_count)
        base = 5.0 + 3.5 * (i % g_count)
        y = (base + rng.expovariate(0.08)) * scale
        w = 0.0 if (i % 23 == 0) else (0.5 + (i % 11) * 0.25) * weight_scale
        buf.append(g)
        buf.append(y)
        buf.append(w)
    out = Path(path)
    with out.open("wb") as fh:
        fh.write(struct.pack(HEADER_FMT, MAGIC, rows, 0))
        buf.tofile(fh)
    return out


def _validate_epsilon(epsilon):
    if not isinstance(epsilon, (int, float)) or isinstance(epsilon, bool):
        raise ValueError("invalid epsilon")
    if not math.isfinite(epsilon) or epsilon <= 0.0 or epsilon > 10.0 or abs(epsilon - 1.0) < 1e-6:
        raise ValueError("epsilon out of range")
    return float(epsilon)


def _to_double_array(flat_rows):
    if isinstance(flat_rows, array) and flat_rows.typecode == "d":
        return flat_rows
    if isinstance(flat_rows, (bytes, bytearray)):
        buf = array("d")
        buf.frombytes(bytes(flat_rows))
        return buf
    return array("d", flat_rows)


def audit(flat_rows, *, epsilon=0.5, shard_rows=4096):
    eps = _validate_epsilon(epsilon)
    if not isinstance(shard_rows, int) or isinstance(shard_rows, bool) or shard_rows <= 0:
        raise ValueError("invalid shard_rows")

    buf = _to_double_array(flat_rows)
    if len(buf) == 0 or len(buf) % 3 != 0:
        raise ValueError("flat_rows length must be a positive multiple of 3")
    n = len(buf) // 3

    res = _IneqResult()
    rc = _core().ineq_audit_buffer(
        (ctypes.c_double * len(buf)).from_buffer(buf),
        ctypes.c_size_t(n), ctypes.c_double(eps), ctypes.byref(res),
    )
    if rc == -1:
        raise ValueError("invalid record value")
    if rc == -2:
        raise MemoryError("audit core out of memory")
    if rc != 0:
        raise ValueError("audit failed")
    return _result_to_dict(res, n)


def _result_to_dict(res, n):
    has_l = bool(res.has_theil_l)
    return {
        "ok": True,
        "n": int(res.n if res.n else n),
        "positive": int(res.positive),
        "active_groups": int(res.active_groups),
        "mean": float(res.mean),
        "gini": float(res.gini),
        "theil_t": float(res.theil_t),
        "theil_t_between": float(res.theil_t_between),
        "theil_t_within": float(res.theil_t_within),
        "theil_l": float(res.theil_l) if has_l else None,
        "theil_l_between": float(res.theil_l_between) if has_l else None,
        "theil_l_within": float(res.theil_l_within) if has_l else None,
        "atkinson": float(res.atkinson),
        "lorenz_deciles": [float(x) for x in res.lorenz],
    }


def audit_file(path, *, epsilon=0.5, shard_rows=4096):
    eps = _validate_epsilon(epsilon)
    if not isinstance(shard_rows, int) or isinstance(shard_rows, bool) or shard_rows <= 0:
        raise ValueError("invalid shard_rows")

    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError as exc:
        raise OSError(f"cannot read audit input: {exc}") from exc
    if len(raw) < HEADER_SIZE:
        raise ValueError("file too short")
    magic, n, reserved = struct.unpack(HEADER_FMT, raw[:HEADER_SIZE])
    if magic != MAGIC or n == 0 or reserved != 0:
        raise ValueError("invalid header")
    expected = HEADER_SIZE + n * 24
    if len(raw) != expected:
        raise ValueError("unexpected file size")

    res = _IneqResult()
    rc = _core().ineq_audit_file(
        str(p).encode("utf-8"), ctypes.c_double(eps), ctypes.byref(res),
    )
    if rc == -3:
        raise OSError("cannot open audit input")
    if rc == -2:
        raise MemoryError("audit core out of memory")
    if rc != 0:
        raise ValueError("invalid record value")
    return _result_to_dict(res, n)


def bench(rows=500000, groups=16, seed=55):
    tmp_dir = Path(".tmp")
    tmp_dir.mkdir(exist_ok=True)
    data_path = tmp_dir / "bench_ineq.bin"
    generate(data_path, rows=rows, groups=groups, seed=seed)
    t0 = time.perf_counter()
    res = audit_file(data_path, epsilon=0.5)
    elapsed = time.perf_counter() - t0
    res["seconds"] = elapsed
    res["rss_bytes"] = _rss_bytes()
    return res


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ineqstat.py")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("gen")
    p_gen.add_argument("path")
    p_gen.add_argument("--rows", type=int, default=500000)
    p_gen.add_argument("--groups", type=int, default=16)
    p_gen.add_argument("--seed", type=int, default=55)
    p_gen.add_argument("--scale", type=float, default=1.0)
    p_gen.add_argument("--weight-scale", type=float, default=1.0)

    p_aud = sub.add_parser("audit")
    p_aud.add_argument("path")
    p_aud.add_argument("--epsilon", type=float, default=0.5)
    p_aud.add_argument("--shard-rows", type=int, default=4096)

    p_bench = sub.add_parser("bench")
    p_bench.add_argument("--rows", type=int, default=500000)
    p_bench.add_argument("--groups", type=int, default=16)
    p_bench.add_argument("--seed", type=int, default=55)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "gen":
            generate(args.path, rows=args.rows, groups=args.groups, seed=args.seed,
                     scale=args.scale, weight_scale=args.weight_scale)
            print(json.dumps({"ok": True, "path": args.path, "rows": args.rows}))
        elif args.cmd == "audit":
            out = audit_file(args.path, epsilon=args.epsilon, shard_rows=args.shard_rows)
            print(json.dumps(out, allow_nan=False))
        elif args.cmd == "bench":
            out = bench(rows=args.rows, groups=args.groups, seed=args.seed)
            print(json.dumps(out, allow_nan=False))
    except (ValueError, OSError, MemoryError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
