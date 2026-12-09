"""Weighted discrete information statistics backed by the C11 kernel."""

import array
import ctypes
import json
import operator
import sys
import time
from pathlib import Path


_HERE = Path(__file__).resolve().parent
_LIBRARY_PATH = _HERE / "libhiststat.so"

try:
    _kernel = ctypes.CDLL(str(_LIBRARY_PATH))
except OSError as exc:  # pragma: no cover - build failure is reported at import
    raise ImportError(
        f"cannot load native histogram kernel {_LIBRARY_PATH}; run 'make all'"
    ) from exc

_kernel.hkernel_analyze.argtypes = [
    ctypes.POINTER(ctypes.c_int32),
    ctypes.POINTER(ctypes.c_int32),
    ctypes.POINTER(ctypes.c_double),
    ctypes.c_size_t,
    ctypes.c_int,
    ctypes.POINTER(ctypes.c_double),
    ctypes.POINTER(ctypes.c_size_t),
]
_kernel.hkernel_analyze.restype = ctypes.c_int

_METRIC_KEYS = (
    "h_a",
    "h_b",
    "h_ab",
    "mi",
    "nmi",
    "jsd",
    "gini_a",
    "n_eff",
)

_KERNEL_ERRORS = {
    1: "native kernel received a null input pointer",
    2: "sample sequences must be non-empty",
    3: "n_bins must be an integer in [1, 256]",
    4: "category values must satisfy 0 <= value < n_bins",
    5: "weights must be finite and non-negative",
    6: "at least one positive weight is required",
    7: "native kernel ran out of memory",
}

_INT32_SIZE = ctypes.sizeof(ctypes.c_int32)
_FLOAT64_SIZE = ctypes.sizeof(ctypes.c_double)


def _sequence_length(values, name):
    try:
        return len(values)
    except TypeError as exc:
        raise ValueError(f"{name} must be a sized sequence") from exc


def _as_int32_array(values, name):
    if (
        isinstance(values, array.array)
        and values.typecode == "i"
        and values.itemsize == _INT32_SIZE
    ):
        return values
    try:
        return array.array("i", values)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must contain integer category codes") from exc


def _as_float64_array(values, name):
    if (
        isinstance(values, array.array)
        and values.typecode == "d"
        and values.itemsize == _FLOAT64_SIZE
    ):
        return values
    try:
        return array.array("d", values)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must contain finite numeric weights") from exc


def analyze(a, b, w, n_bins=32):
    """Compute weighted discrete information metrics.

    See README.md for the complete input contract and metric definitions.
    The native kernel performs validation and all numerical accumulation.
    """
    n_a = _sequence_length(a, "a")
    n_b = _sequence_length(b, "b")
    n_w = _sequence_length(w, "w")

    if n_a == 0:
        raise ValueError("a must not be empty")
    if n_a != n_b or n_a != n_w:
        raise ValueError("a, b and w must have the same length")

    try:
        bin_count = operator.index(n_bins)
    except TypeError as exc:
        raise ValueError("n_bins must be an integer in [1, 256]") from exc
    if not 1 <= bin_count <= 256:
        raise ValueError("n_bins must be in [1, 256]")

    a_array = _as_int32_array(a, "a")
    b_array = _as_int32_array(b, "b")
    w_array = _as_float64_array(w, "w")

    if len(a_array) != n_a or len(b_array) != n_b or len(w_array) != n_w:
        raise ValueError("a, b and w must have the same length")

    a_pointer = ctypes.cast(
        a_array.buffer_info()[0], ctypes.POINTER(ctypes.c_int32)
    )
    b_pointer = ctypes.cast(
        b_array.buffer_info()[0], ctypes.POINTER(ctypes.c_int32)
    )
    w_pointer = ctypes.cast(
        w_array.buffer_info()[0], ctypes.POINTER(ctypes.c_double)
    )

    metrics = (ctypes.c_double * len(_METRIC_KEYS))()
    n_positive = ctypes.c_size_t(0)

    status = _kernel.hkernel_analyze(
        a_pointer,
        b_pointer,
        w_pointer,
        ctypes.c_size_t(n_a),
        ctypes.c_int(bin_count),
        metrics,
        ctypes.byref(n_positive),
    )

    if status != 0:
        raise ValueError(_KERNEL_ERRORS.get(status, f"hkernel_analyze failed ({status})"))

    result = {key: float(metrics[index]) for index, key in enumerate(_METRIC_KEYS)}
    result["n_pos"] = int(n_positive.value)
    return result


def run_bench():
    n = 500000
    a = array.array("i", ((i * 13 + 7) % 32 for i in range(n)))
    b = array.array("i", ((i * 17 + (i % 5)) % 32 for i in range(n)))
    w = array.array("d", (1.0 + (i % 9) * 0.25 for i in range(n)))
    t0 = time.perf_counter()
    r = analyze(a, b, w, n_bins=32)
    dt = time.perf_counter() - t0
    print(json.dumps({"ok": True, "n": n, "seconds": round(dt, 4), "mi": round(r["mi"], 6), "n_eff": round(r["n_eff"], 2)}))


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "bench":
        run_bench()
    else:
        sys.exit("usage: python3 histstat.py bench")
