"""Weighted PCA variance spectrum and reconstruction audit CLI & Python API.

The performance-critical accounting runs in the native C core (``src/pca.c``)
loaded through :mod:`ctypes`.  A numerically equivalent pure-Python
implementation is used only when the shared library cannot be loaded.

The covariance is accumulated with a stable weighted Welford recurrence over
deviations from the running weighted mean (never via raw second moments of
large-offset values), so fixed baseline shifts, orthogonal channel rotations,
weight-unit rescaling, row permutation and arbitrary chunking leave the
spectrum unchanged to floating-point round-off.
"""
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

MAGIC = b"PCAST01\x00"
HEADER_FMT = "<8sQQ"
HEADER_SIZE = struct.calcsize(HEADER_FMT)
MAX_FEATURES = 16


def _rss_bytes():
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


# Native return codes (mirror src/pca.c).
RC_OK = 0
RC_BADARG = -1
RC_ALLOC = -2
RC_OPEN = -3
RC_RANGE = -4

# Rank-deficiency threshold from the specification.
DEGEN_REL = 1e-12


class _PcaResult(ctypes.Structure):
    _fields_ = [
        ("n", ctypes.c_uint64),
        ("features", ctypes.c_uint64),
        ("k", ctypes.c_uint64),
        ("positive", ctypes.c_uint64),
        ("total_variance", ctypes.c_double),
        ("eigenvalues", ctypes.c_double * MAX_FEATURES),
        ("explained_ratio", ctypes.c_double * MAX_FEATURES),
        ("cumulative_k", ctypes.c_double),
        ("reconstruction_mse", ctypes.c_double),
        ("effective_rank", ctypes.c_double),
        ("spectral_entropy", ctypes.c_double),
        ("has_condition", ctypes.c_int),
        ("condition_number", ctypes.c_double),
    ]


def _configure_core(lib):
    lib.pca_audit_buffer.argtypes = [
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_size_t,
        ctypes.c_size_t,
        ctypes.POINTER(_PcaResult),
    ]
    lib.pca_audit_buffer.restype = ctypes.c_int
    lib.pca_audit_file_ex.argtypes = [
        ctypes.c_char_p,
        ctypes.c_size_t,
        ctypes.c_size_t,
        ctypes.POINTER(_PcaResult),
    ]
    lib.pca_audit_file_ex.restype = ctypes.c_int


def _load_native_core():
    """Load libpcacore located next to this module, or via the loader path."""
    here = Path(__file__).resolve().parent
    for name in ("libpcacore.dylib", "libpcacore.so", "libpcacore.dll"):
        candidate = here / name
        if candidate.is_file():
            try:
                lib = ctypes.CDLL(str(candidate))
                _configure_core(lib)
            except (OSError, AttributeError):
                continue
            return lib
    try:
        from ctypes.util import find_library

        found = find_library("pcacore")
        if found:
            lib = ctypes.CDLL(found)
            _configure_core(lib)
            return lib
    except (OSError, ImportError, AttributeError):
        pass
    return None


_CORE = _load_native_core()


def _validate_options(features, k, shard_rows):
    if not isinstance(features, int) or isinstance(features, bool) or not (
        1 <= features <= MAX_FEATURES
    ):
        raise ValueError("invalid features")
    if not isinstance(k, int) or isinstance(k, bool) or not (1 <= k <= features):
        raise ValueError("invalid k")
    if not isinstance(shard_rows, int) or isinstance(shard_rows, bool) or shard_rows <= 0:
        raise ValueError("invalid shard_rows")


def _raise_native_error(rc, path=None):
    if rc == RC_OK:
        return
    if rc == RC_OPEN:
        raise OSError(2, "cannot open PCA data file",
                      str(path) if path is not None else None)
    if rc == RC_ALLOC:
        raise OSError(12, "cannot allocate PCA workspace",
                      str(path) if path is not None else None)
    if rc == RC_RANGE:
        raise ValueError("PCA result exceeds finite float64 range")
    raise ValueError("invalid PCA input or audit failed (native code %d)" % rc)


def _summary_from_eigs(eigs, p, k, n, positive):
    """Build the public result dictionary from descending covariance eigenvalues."""
    eigs = sorted((float(e) for e in eigs), reverse=True)
    if len(eigs) != p:
        raise ValueError("internal eigenvalue count mismatch")

    top = eigs[0] if p else 0.0
    neg_tol = DEGEN_REL * (top if top > 0.0 else 1.0)
    clean = []
    for e in eigs:
        if e < 0.0:
            # Stable centering makes the covariance PSD up to round-off; only
            # clamp round-off-sized negatives to the documented non-negative spectrum.
            if e >= -neg_tol:
                e = 0.0
            else:
                raise ValueError("covariance spectrum has a non-roundoff negative eigenvalue")
        clean.append(e)
    eigs = clean

    tr = sum(eigs)
    if not all(math.isfinite(e) for e in eigs) or not math.isfinite(tr):
        raise ValueError("PCA output exceeds finite float64 range")

    if tr <= 0.0:
        return {
            "ok": True,
            "n": int(n),
            "features": p,
            "k": int(k),
            "positive": int(positive),
            "total_variance": 0.0,
            "eigenvalues": [0.0] * p,
            "explained_ratio": [0.0] * p,
            "cumulative_k": 0.0,
            "reconstruction_mse": 0.0,
            "effective_rank": 0.0,
            "spectral_entropy": 0.0,
            "condition_number": None,
        }

    ratios = [e / tr for e in eigs]
    head = sum(eigs[:k])
    cum_k = head / tr
    recon = sum(eigs[k:])
    r2sum = sum(r * r for r in ratios)
    eff_rank = (1.0 / r2sum) if r2sum > 0.0 else 0.0
    entropy = -sum(r * math.log(r) for r in ratios if r > 0.0)
    if entropy == 0.0:
        entropy = 0.0  # normalize -0.0 from exact rank-one spectra

    if eigs[-1] > DEGEN_REL * eigs[0]:
        cond = eigs[0] / eigs[-1]
    else:
        cond = None

    for value in (tr, cum_k, recon, eff_rank, entropy):
        if not math.isfinite(value):
            raise ValueError("PCA output exceeds finite float64 range")
    if cond is not None and not math.isfinite(cond):
        raise ValueError("PCA output exceeds finite float64 range")

    return {
        "ok": True,
        "n": int(n),
        "features": p,
        "k": int(k),
        "positive": int(positive),
        "total_variance": tr,
        "eigenvalues": eigs,
        "explained_ratio": ratios,
        "cumulative_k": cum_k,
        "reconstruction_mse": recon,
        "effective_rank": eff_rank,
        "spectral_entropy": entropy,
        "condition_number": cond,
    }


def _result_from_native(res):
    p = int(res.features)
    if not (1 <= p <= MAX_FEATURES):
        raise ValueError("native core returned invalid feature count")
    eigs = [float(res.eigenvalues[j]) for j in range(p)]
    return _summary_from_eigs(eigs, p, int(res.k), int(res.n), int(res.positive))


def generate(path, rows=500000, features=8, seed=57, offset=0.0, scale=1.0, weight_scale=1.0):
    rng = random.Random(seed)
    p = max(1, min(int(features), MAX_FEATURES))
    out = Path(path)
    chunk = 4096
    with out.open("wb") as fh:
        fh.write(struct.pack(HEADER_FMT, MAGIC, rows, p))
        rem = rows
        i = 0
        while rem > 0:
            take = chunk if rem > chunk else rem
            buf = array("d")
            for _ in range(take):
                z1 = rng.gauss(0.0, 2.0)
                z2 = rng.gauss(0.0, 1.0)
                for j in range(p):
                    v = offset * (j + 1) + ((0.8 if j % 2 == 0 else -0.4) * z1 + (0.3 * (j % 3) - 0.2) * z2 + rng.gauss(0.0, 0.35 + 0.05 * j)) * scale
                    buf.append(v)
                w = 0.0 if (i % 31 == 0) else (0.5 + (i % 7) * 0.25) * weight_scale
                buf.append(w)
                i += 1
            buf.tofile(fh)
            rem -= take
    return out


def _jacobi_py(mat, p):
    a = [row[:] for row in mat]
    for _ in range(120):
        max_off = 0.0
        for i in range(p):
            for j in range(i + 1, p):
                aij = a[i][j]
                max_off = max(max_off, abs(aij))
                if aij == 0.0:
                    continue
                aii, ajj = a[i][i], a[j][j]
                tau = (ajj - aii) / (2.0 * aij)
                if tau >= 0.0:
                    t = 1.0 / (tau + math.hypot(1.0, tau))
                else:
                    t = -1.0 / (-tau + math.hypot(1.0, tau))
                c = 1.0 / math.hypot(1.0, t)
                s = t * c
                a[i][i] = aii - t * aij
                a[j][j] = ajj + t * aij
                a[i][j] = a[j][i] = 0.0
                for r in range(p):
                    if r == i or r == j:
                        continue
                    ari, arj = a[r][i], a[r][j]
                    ni = c * ari - s * arj
                    nj = s * ari + c * arj
                    a[r][i] = a[i][r] = ni
                    a[r][j] = a[j][r] = nj
        scale = max(1.0, max(abs(a[i][i]) for i in range(p)))
        if max_off <= 1e-14 * scale:
            break
    return sorted((a[i][i] for i in range(p)), reverse=True)


def _audit_py(buf, features, k):
    """Pure-Python stable weighted Welford path (fallback only)."""
    p = features
    stride = p + 1
    n = len(buf) // stride

    started = False
    w_total = 0.0
    w_max = 0.0
    positive = 0
    anchor = None
    mean = [0.0] * p
    scatter = [[0.0] * p for _ in range(p)]

    for i in range(n):
        base = i * stride
        w = buf[base + p]
        if not math.isfinite(w) or w < 0.0:
            raise ValueError("invalid weight")
        xs = [buf[base + j] for j in range(p)]
        if not all(math.isfinite(x) for x in xs):
            raise ValueError("non-finite feature")
        if w == 0.0:
            continue
        positive += 1

        if not started:
            started = True
            w_max = w
            w_total = 1.0
            anchor = xs[:]
            mean = [0.0] * p
            continue

        if w > w_max:
            factor = w_max / w
            w_total *= factor
            for a in range(p):
                row = scatter[a]
                for b in range(p):
                    row[b] *= factor
            w_max = w

        y = [xs[j] - anchor[j] for j in range(p)]
        q = w / w_max
        w_new = w_total + q
        alpha = q / w_new
        delta = [y[j] - mean[j] for j in range(p)]
        for j in range(p):
            mean[j] += alpha * delta[j]
        for a in range(p):
            da = delta[a]
            row = scatter[a]
            for b in range(p):
                row[b] += q * da * (y[b] - mean[b])
        w_total = w_new

    if positive == 0 or w_total <= 0.0:
        raise ValueError("no positive weights")

    cov = [[0.0] * p for _ in range(p)]
    for a in range(p):
        for b in range(p):
            cov[a][b] = 0.5 * (scatter[a][b] + scatter[b][a]) / w_total

    eigs = _jacobi_py(cov, p)
    return _summary_from_eigs(eigs, p, k, n, positive)


def _audit_file_py(path, k=2):
    p_path = Path(path)
    raw = p_path.read_bytes()
    if len(raw) < HEADER_SIZE:
        raise ValueError("file too short")
    magic, n, features = struct.unpack(HEADER_FMT, raw[:HEADER_SIZE])
    if magic != MAGIC or n == 0 or not (1 <= features <= MAX_FEATURES):
        raise ValueError("invalid header")
    if len(raw) != HEADER_SIZE + n * (features + 1) * 8:
        raise ValueError("unexpected file size")
    buf = array("d")
    buf.frombytes(raw[HEADER_SIZE:])
    return _audit_py(buf, features, k)


def audit(flat_rows, features, *, k=2, shard_rows=4096):
    _validate_options(features, k, shard_rows)

    if isinstance(flat_rows, array):
        buf = flat_rows
    else:
        try:
            buf = array("d", flat_rows)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("flat_rows must be a numeric sequence of float64 values") from exc

    stride = features + 1
    length = len(buf)
    if length == 0 or length % stride != 0:
        raise ValueError("flat_rows length must be a positive multiple of features+1")
    n = length // stride

    if _CORE is not None:
        res = _PcaResult()
        addr = buf.buffer_info()[0]
        rc = _CORE.pca_audit_buffer(addr, n, features, k, ctypes.byref(res))
        if rc != RC_OK:
            _raise_native_error(rc)
        return _result_from_native(res)

    return _audit_py(buf, features, k)


def audit_file(path, *, k=2, shard_rows=4096):
    if not isinstance(k, int) or isinstance(k, bool) or k < 1:
        raise ValueError("invalid k")
    if not isinstance(shard_rows, int) or isinstance(shard_rows, bool) or shard_rows <= 0:
        raise ValueError("invalid shard_rows")

    if _CORE is not None:
        # The chunk hint only bounds native read blocks; results are independent
        # of the sharding (the accumulator is a single stable pass).
        chunk = shard_rows if shard_rows <= 65536 else 65536
        res = _PcaResult()
        rc = _CORE.pca_audit_file_ex(os.fsencode(str(path)), k, chunk, ctypes.byref(res))
        if rc != RC_OK:
            _raise_native_error(rc, path)
        return _result_from_native(res)

    return _audit_file_py(path, k=k)


def bench(rows=500000, features=8, k=3, seed=57):
    tmp_dir = Path(".tmp")
    tmp_dir.mkdir(exist_ok=True)
    data_path = tmp_dir / "bench_pca.bin"
    generate(data_path, rows=rows, features=features, seed=seed)
    t0 = time.perf_counter()
    res = audit_file(data_path, k=k)
    elapsed = time.perf_counter() - t0
    res["seconds"] = elapsed
    res["rss_bytes"] = _rss_bytes()
    return res


def main(argv=None):
    parser = argparse.ArgumentParser(prog="pcastat.py")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("gen")
    p_gen.add_argument("path")
    p_gen.add_argument("--rows", type=int, default=500000)
    p_gen.add_argument("--features", type=int, default=8)
    p_gen.add_argument("--seed", type=int, default=57)
    p_gen.add_argument("--offset", type=float, default=0.0)
    p_gen.add_argument("--scale", type=float, default=1.0)
    p_gen.add_argument("--weight-scale", type=float, default=1.0)

    p_aud = sub.add_parser("audit")
    p_aud.add_argument("path")
    p_aud.add_argument("--k", type=int, default=2)
    p_aud.add_argument("--shard-rows", type=int, default=4096)

    p_bench = sub.add_parser("bench")
    p_bench.add_argument("--rows", type=int, default=500000)
    p_bench.add_argument("--features", type=int, default=8)
    p_bench.add_argument("--k", type=int, default=3)
    p_bench.add_argument("--seed", type=int, default=57)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "gen":
            generate(args.path, rows=args.rows, features=args.features, seed=args.seed,
                     offset=args.offset, scale=args.scale, weight_scale=args.weight_scale)
            print(json.dumps({"ok": True, "path": args.path, "rows": args.rows}))
        elif args.cmd == "audit":
            out = audit_file(args.path, k=args.k, shard_rows=args.shard_rows)
            print(json.dumps(out, allow_nan=False))
        elif args.cmd == "bench":
            out = bench(rows=args.rows, features=args.features, k=args.k, seed=args.seed)
            print(json.dumps(out, allow_nan=False))
    except (ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
