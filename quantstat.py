"""Weighted robust location & scale estimator backed by a C11 kernel.

The native kernel is invoked through ctypes with zero-copy pointer hand-off:
``array('d')`` / ``memoryview`` / any C-contiguous double buffer is passed
directly, without an intermediate Python list.  Pure-Python iterables are
materialized once into an ``array('d')``.

All numerical semantics (permutation invariance, weight-scale invariance,
translation / reflection equivariance, zero-weight immunity, exact trimmed
mass, degenerate-scale protection and input validation) live in
``src/qkernel.c``; this module only handles buffer adaptation and error
translation.
"""
import array
import ctypes
import json
import math
import os
import sys
import time


_LIB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "libquantstat.so")
_lib = ctypes.CDLL(_LIB_PATH)
_qkernel = _lib.qkernel_summarize
_qkernel.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
    ctypes.c_void_p, ctypes.c_size_t, ctypes.c_double, ctypes.c_double,
    ctypes.c_void_p, ctypes.POINTER(ctypes.c_double),
    ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double),
    ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_size_t),
]
_qkernel.restype = ctypes.c_int

# Must match the QK_ERR_* codes in src/qkernel.c.
_ERR_MESSAGES = {
    1: "empty input",
    2: "xs and ws must have equal length",
    3: "xs contains NaN or infinite value",
    4: "weights must be finite and non-negative",
    5: "total positive weight must be greater than zero",
    6: "invalid quantile / alpha / huber_k parameter",
    7: "out of memory",
}


def _as_double_buffer(obj):
    """Return (ctypes pointer, keepalive) over a contiguous double buffer.

    Zero-copy for array('d') and compatible memoryviews; anything else
    (lists, tuples, generators, ...) is consumed once into array('d').
    """
    if isinstance(obj, array.array) and obj.typecode == "d":
        if len(obj) == 0:
            return None, obj
        ptr = (ctypes.c_double * len(obj)).from_buffer(obj)
        return ctypes.cast(ptr, ctypes.c_void_p), ptr
    if isinstance(obj, memoryview):
        if obj.format != "d" or not obj.contiguous:
            # Numeric conversion (never raw byte reinterpretation).
            buf = array.array("d", obj)
            return _as_double_buffer(buf)
        if len(obj) == 0:
            return None, obj
        try:
            ptr = (ctypes.c_double * len(obj)).from_buffer(obj)
        except (BufferError, TypeError):
            # Read-only view: one defensive copy, still a native double array.
            ptr = (ctypes.c_double * len(obj)).from_buffer_copy(obj)
        return ctypes.cast(ptr, ctypes.c_void_p), ptr
    # Generic iterable path: materialize exactly once.
    buf = array.array("d", obj)
    return _as_double_buffer(buf)


def summarize(xs, ws, qs=(0.1, 0.25, 0.5, 0.75, 0.9), alpha=0.1, huber_k=1.345):
    # Cheap structural checks before touching native memory.
    try:
        n = len(xs)
        nw = len(ws)
    except TypeError:
        raise ValueError("xs and ws must be sized sequences")
    if n == 0:
        raise ValueError("xs and ws must contain at least one element")
    if n != nw:
        raise ValueError("xs and ws must have equal length")

    qlist = tuple(float(q) for q in qs)
    for q in qlist:
        if not math.isfinite(q) or q < 0.0 or q > 1.0:
            raise ValueError("every quantile must lie in [0, 1]")
    if (not isinstance(alpha, (int, float)) or not math.isfinite(alpha)
            or alpha < 0.0 or alpha >= 0.5):
        raise ValueError("alpha must lie in [0, 0.5)")
    if (not isinstance(huber_k, (int, float)) or not math.isfinite(huber_k)
            or huber_k <= 0.0):
        raise ValueError("huber_k must be positive and finite")

    x_ptr, x_keep = _as_double_buffer(xs)
    w_ptr, w_keep = _as_double_buffer(ws)
    nq = len(qlist)
    q_arr = (ctypes.c_double * nq)(*qlist) if nq else None
    out_q = (ctypes.c_double * nq)() if nq else None
    out_median = ctypes.c_double(0.0)
    out_mad = ctypes.c_double(0.0)
    out_trimmed = ctypes.c_double(0.0)
    out_huber = ctypes.c_double(0.0)
    out_neff = ctypes.c_size_t(0)

    rc = _qkernel(
        x_ptr, w_ptr, ctypes.c_size_t(n),
        ctypes.cast(q_arr, ctypes.c_void_p), ctypes.c_size_t(nq),
        ctypes.c_double(float(alpha)), ctypes.c_double(float(huber_k)),
        ctypes.cast(out_q, ctypes.c_void_p),
        ctypes.byref(out_median), ctypes.byref(out_mad),
        ctypes.byref(out_trimmed), ctypes.byref(out_huber),
        ctypes.byref(out_neff),
    )
    if rc != 0:
        if rc == 7:
            raise MemoryError(_ERR_MESSAGES[rc])
        raise ValueError(_ERR_MESSAGES.get(rc, "invalid input"))

    return {
        "quantiles": [out_q[i] for i in range(nq)],
        "median": out_median.value,
        "mad": out_mad.value,
        "trimmed_mean": out_trimmed.value,
        "huber_loc": out_huber.value,
        "n_effective": int(out_neff.value),
    }


def run_bench():
    n = 500000
    xs = array.array(
        "d",
        ((i * 2654435761 % 1000003) / 1000.0 - 500.0 for i in range(n)),
    )
    ws = array.array("d", (1.0 + (i % 7) * 0.5 for i in range(n)))
    t0 = time.perf_counter()
    res = summarize(xs, ws)
    dt = time.perf_counter() - t0
    print(json.dumps({
        "ok": True,
        "n": n,
        "seconds": round(dt, 4),
        "median": round(res["median"], 6),
        "mad": round(res["mad"], 6),
    }))
    return dt


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "bench":
        run_bench()
    else:
        sys.exit("usage: python3 quantstat.py bench")
