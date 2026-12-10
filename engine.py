"""Thin Python adapter for the compact C11 survival analysis core."""

import ctypes as ct
import json
import math
import os
from pathlib import Path

LIBRARY_PATH = Path(__file__).with_name("libsurvcore.dylib")
NATIVE = ct.CDLL(str(LIBRARY_PATH))

# Legacy bindings retained for compatibility with the native helper API.
NATIVE.surv_limits.argtypes = [ct.c_size_t, ct.c_size_t]
NATIVE.surv_limits.restype = ct.c_int
NATIVE.surv_tick.argtypes = [ct.c_double]
NATIVE.surv_tick.restype = ct.c_double
tick = NATIVE.surv_tick


class Curve(ct.Structure):
    _fields_ = [(name, ct.c_double)
                for name in ("survival", "greenwood", "area", "time")]


NATIVE.surv_advance.argtypes = [ct.POINTER(Curve), ct.c_double,
                                 ct.c_double, ct.c_double]
NATIVE.surv_advance.restype = ct.c_double
advance = NATIVE.surv_advance
NATIVE.surv_joint.argtypes = [ct.c_double, ct.c_double, ct.c_double, ct.c_int]
NATIVE.surv_joint.restype = ct.c_double
joint = NATIVE.surv_joint

NATIVE.surv_analyze_file.argtypes = [
    ct.c_char_p,
    ct.POINTER(ct.c_double),
    ct.c_size_t,
    ct.c_double,
    ct.c_double,
    ct.c_size_t,
    ct.POINTER(ct.c_void_p),
    ct.POINTER(ct.c_size_t),
]
NATIVE.surv_analyze_file.restype = ct.c_int
NATIVE.surv_free_json.argtypes = [ct.c_void_p]
NATIVE.surv_free_json.restype = None

SURV_OK = 0
SURV_DATA = 1
SURV_SPEC = 2
SURV_RESOURCE = 3

_ERROR_BY_NATIVE_CODE = {
    SURV_DATA: "ERR_DATA",
    SURV_SPEC: "ERR_SPEC",
    SURV_RESOURCE: "ERR_RESOURCE",
}


def _error(error_code):
    return {"ok": False, "error_code": error_code}


def analyze(path, times, origin, tau, shards):
    """Run one complete analysis through the native core.

    Sharding is an input-partitioning option at the CLI contract level.  The
    native pass uses one globally sorted, tied-time-aggregated timeline, so
    every shard count produces exactly the same pooled result.
    """
    try:
        query_times = [float(value) for value in times]
        origin_value = float(origin)
        tau_value = float(tau)
        shard_count = int(shards)
    except (TypeError, ValueError, OverflowError):
        return _error("ERR_SPEC")

    if (not all(math.isfinite(value) for value in query_times) or
            not math.isfinite(origin_value) or not math.isfinite(tau_value) or
            origin_value > tau_value or shard_count < 1):
        return _error("ERR_SPEC")

    path_text = os.fspath(path)
    path_bytes = os.fsencode(path_text)
    if b"\x00" in path_bytes:
        return _error("ERR_DATA")

    query_array_type = ct.c_double * len(query_times)
    query_array = query_array_type(*query_times)
    output_pointer = ct.c_void_p()
    output_length = ct.c_size_t()

    native_code = NATIVE.surv_analyze_file(
        path_bytes,
        query_array,
        len(query_times),
        origin_value,
        tau_value,
        shard_count,
        ct.byref(output_pointer),
        ct.byref(output_length),
    )

    if native_code != SURV_OK:
        return _error(_ERROR_BY_NATIVE_CODE.get(native_code, "ERR_RESOURCE"))

    try:
        raw_json = ct.string_at(output_pointer.value, output_length.value)
        payload = json.loads(raw_json.decode("utf-8"))
    finally:
        NATIVE.surv_free_json(output_pointer)

    return {
        "ok": True,
        "rows": payload["rows"],
        "times": query_times,
        "origin": origin_value,
        "tau": tau_value,
        "groups": payload["groups"],
        "logrank": payload["logrank"],
    }
