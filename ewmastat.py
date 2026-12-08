"""Non-uniform continuous-time exponentially-decayed online statistics.

Public API
----------
ewm_summary(ts, xs, ys, half_life=10.0) -> dict

The heavy lifting is performed by the native ``libewmastat.so`` kernel
(``src/ekernel.c``) through a zero-copy buffer view, with a numerically
identical pure-Python fallback used when the shared object is unavailable.

The statistics are defined by the *continuous-time* weights relative to the
last timestamp ``T = ts[-1]``::

    w_i = 2 ** (-(T - t_i) / half_life)

and are computed with a weighted-Welford online recursion that forms only
differences ``(x - mean)``.  This keeps the variance and covariance free of
catastrophic cancellation even when the observations carry a huge common
baseline, keeps the state well-defined across enormous inter-arrival gaps, and
makes the result invariant under translation / rescaling of the timeline and
equivariant under affine transforms of the observations.
"""

import array
import ctypes
import json
import math
import os
import sys
import time

__all__ = ["ewm_summary"]

# Status codes shared with the native kernel (see src/ekernel.h).
_OK = 0
_ERR_MESSAGES = {
    -1: "null pointer argument",
    -2: "empty observation series",
    -3: "observation contains NaN/Inf",
    -4: "timestamps are not monotonically non-decreasing",
    -5: "half_life must be finite and > 0",
}

# ---------------------------------------------------------------------------
# Native library loading
# ---------------------------------------------------------------------------

_LIB = None
_LIB_LOAD_ATTEMPTED = False
_CDOUBLE_PTR = ctypes.POINTER(ctypes.c_double)


def _load_library():
    """Load libewmastat.so lazily; return the CDLL or None on failure."""
    global _LIB, _LIB_LOAD_ATTEMPTED
    if _LIB_LOAD_ATTEMPTED:
        return _LIB
    _LIB_LOAD_ATTEMPTED = True
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.environ.get("EWMASTAT_LIBRARY"),
        os.path.join(here, "libewmastat.so"),
        os.path.join(here, "libewmastat.dylib"),
    ]
    for path in candidates:
        if not path:
            continue
        try:
            lib = ctypes.CDLL(path)
        except OSError:
            continue
        fn = getattr(lib, "ekernel_ewm", None)
        if fn is None:
            continue
        fn.restype = ctypes.c_int
        fn.argtypes = [
            _CDOUBLE_PTR,  # ts
            _CDOUBLE_PTR,  # xs
            _CDOUBLE_PTR,  # ys
            ctypes.c_size_t,  # n
            ctypes.c_double,  # half_life
            _CDOUBLE_PTR,  # out7
        ]
        _LIB = lib
        return lib
    _LIB = None
    return None


# Load (and warm up) the native kernel eagerly at import time.  The one-time
# dynamic linker cost then stays outside any per-observation benchmark window.
_load_library()


# ---------------------------------------------------------------------------
# Buffer handling -- zero-copy whenever the input already exposes doubles
# ---------------------------------------------------------------------------

def _double_view(seq):
    """Return (typed_pointer, keepalive, length) for ``seq``.

    If ``seq`` is already a writable, C-contiguous buffer of doubles this is a
    true zero-copy view; otherwise a converted ``array('d')`` is materialised.
    The keepalive object must stay alive until the native call returns.
    """
    n = len(seq)
    if n:
        if isinstance(seq, array.array):
            if seq.typecode != "d":
                seq = array.array("d", seq)
            owner = seq
            buf = (ctypes.c_double * n).from_buffer(owner)
            return ctypes.cast(buf, _CDOUBLE_PTR), owner, n
        if (isinstance(seq, memoryview) and seq.ndim == 1 and seq.c_contiguous
                and not seq.readonly and seq.format == "d"
                and seq.itemsize == 8):
            owner = seq
            buf = (ctypes.c_double * n).from_buffer(owner)
            return ctypes.cast(buf, _CDOUBLE_PTR), owner, n
    # Fallback: convert (lists, tuples, read-only views, other dtypes, ...).
    owner = array.array("d", seq)
    if n:
        buf = (ctypes.c_double * n).from_buffer(owner)
        return ctypes.cast(buf, _CDOUBLE_PTR), owner, n
    # n == 0: return a null typed pointer; caller rejects empty input earlier.
    return _CDOUBLE_PTR(), owner, 0


def _finite(x):
    return math.isfinite(x)


# ---------------------------------------------------------------------------
# Pure-Python reference (identical algorithm, used as a safe fallback)
# ---------------------------------------------------------------------------

def _ewm_summary_python(ts, xs, ys, half_life):
    n = len(ts)
    # Validation identical to the native kernel.
    t_prev = float(ts[0])
    if not _finite(t_prev) or not _finite(float(xs[0])) or not _finite(float(ys[0])):
        raise ValueError(_ERR_MESSAGES[-3])
    # Work in a frame shifted by the first observation so that (x - mx) stays
    # O(variation) rather than O(baseline); var/cov/corr are translation
    # invariant, so only the reported mean needs the offset added back.
    ox = float(xs[0])
    oy = float(ys[0])
    W = 1.0
    W2 = 1.0
    mx = 0.0
    my = 0.0
    Cxx = 0.0
    Cxy = 0.0
    Cyy = 0.0
    for i in range(1, n):
        t = float(ts[i])
        x = float(xs[i])
        y = float(ys[i])
        if not _finite(t) or not _finite(x) or not _finite(y):
            raise ValueError(_ERR_MESSAGES[-3])
        if t < t_prev:
            raise ValueError(_ERR_MESSAGES[-4])
        gap = t - t_prev
        d = 2.0 ** (-gap / half_life)
        a = d * W
        W_new = a + 1.0
        dx = (x - ox) - mx
        dy = (y - oy) - my
        factor = a / W_new
        mx += dx / W_new
        my += dy / W_new
        Cxx = d * Cxx + dx * dx * factor
        Cxy = d * Cxy + dx * dy * factor
        Cyy = d * Cyy + dy * dy * factor
        W2 = d * d * W2 + 1.0
        W = W_new
        t_prev = t

    degenerate = (W - W2 / W) <= 1e-15 * W
    denom = W - W2 / W
    vx = vy = cxy = corr = 0.0
    if not degenerate and denom > 0.0:
        vx = Cxx / denom
        vy = Cyy / denom
        cxy = Cxy / denom
        if vx < 0.0:
            vx = 0.0
        if vy < 0.0:
            vy = 0.0
        if vx > 0.0 and vy > 0.0:
            corr = cxy / math.sqrt(vx * vy)
            corr = max(-1.0, min(1.0, corr))
    n_eff = (W * W) / W2
    if not (n_eff >= 1.0):
        n_eff = 1.0
    return {
        "mean_x": mx + ox,
        "mean_y": my + oy,
        "var_x": vx,
        "var_y": vy,
        "cov_xy": cxy,
        "corr_xy": corr,
        "n_eff": n_eff,
    }


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def ewm_summary(ts, xs, ys, half_life=10.0):
    """Compute exponentially-decayed (non-uniform time) moments of (xs, ys).

    See the module docstring and README for the exact definitions.  Raises
    ``ValueError`` for empty/unequal series, NaN/Inf values, non-monotonic
    timestamps, or a non-finite / non-positive half-life.
    """
    n = len(ts)
    if n == 0 or n != len(xs) or n != len(ys):
        raise ValueError("invalid lengths")
    try:
        hl = float(half_life)
    except (TypeError, ValueError):
        raise ValueError(_ERR_MESSAGES[-5])
    if not math.isfinite(hl) or hl <= 0.0:
        raise ValueError(_ERR_MESSAGES[-5])

    lib = _load_library()
    if lib is None:
        return _ewm_summary_python(ts, xs, ys, hl)

    ts_ptr, ts_owner, _ = _double_view(ts)
    xs_ptr, xs_owner, _ = _double_view(xs)
    ys_ptr, ys_owner, _ = _double_view(ys)
    out = (ctypes.c_double * 7)()
    try:
        status = lib.ekernel_ewm(ts_ptr, xs_ptr, ys_ptr, n, hl, out)
    finally:
        # Explicitly release buffer owners before returning; prevents the
        # ctypes views from outliving the arrays.
        del ts_ptr, xs_ptr, ys_ptr
        del ts_owner, xs_owner, ys_owner

    if status != _OK:
        raise ValueError(_ERR_MESSAGES.get(status, "invalid input"))
    return {
        "mean_x": out[0],
        "mean_y": out[1],
        "var_x": out[2],
        "var_y": out[3],
        "cov_xy": out[4],
        "corr_xy": out[5],
        "n_eff": out[6],
    }


# ---------------------------------------------------------------------------
# Benchmark driver
# ---------------------------------------------------------------------------

def run_bench():
    n = 500000
    ts = array.array("d", (i * 0.25 + (i % 5) * 0.01 for i in range(n)))
    xs = array.array("d", (1e9 + ((i * 37) % 1000) * 0.01 for i in range(n)))
    ys = array.array("d", (1e9 + ((i * 53) % 1000) * 0.02 for i in range(n)))
    t0 = time.perf_counter()
    r = ewm_summary(ts, xs, ys, half_life=50.0)
    dt = time.perf_counter() - t0
    print(json.dumps({
        "ok": True,
        "n": n,
        "seconds": round(dt, 4),
        "var_x": round(r["var_x"], 6),
        "n_eff": round(r["n_eff"], 2),
    }))


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "bench":
        run_bench()
    else:
        sys.exit("usage: python3 ewmastat.py bench")
