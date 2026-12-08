"""ctypes binding for the compact native survival analysis engine."""

import ctypes as ct
import math
import os

LIBRARY_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "libsurvcore.dylib"
)
NATIVE = ct.CDLL(LIBRARY_PATH)


class SurvResult(ct.Structure):
    _fields_ = [
        ("rows", ct.c_size_t),
        ("group_count", ct.c_size_t),
        ("groups", ct.POINTER(ct.c_int32)),
        ("query_count", ct.c_size_t),
        ("survival", ct.POINTER(ct.c_double)),
        ("stderr_values", ct.POINTER(ct.c_double)),
        ("rmst", ct.POINTER(ct.c_double)),
        ("chi2", ct.c_double),
        ("df", ct.c_int),
    ]


NATIVE.surv_analyze.argtypes = [
    ct.c_char_p,
    ct.POINTER(ct.c_double),
    ct.c_size_t,
    ct.c_double,
    ct.c_double,
    ct.c_size_t,
    ct.POINTER(SurvResult),
]
NATIVE.surv_analyze.restype = ct.c_int
NATIVE.surv_result_free.argtypes = [ct.POINTER(SurvResult)]
NATIVE.surv_result_free.restype = None

_ERROR_CODES = {
    1: "ERR_DATA",
    2: "ERR_RESOURCE",
    3: "ERR_SPEC",
}


def _log_survival(value):
    if value is not None and value > 0.0 and math.isfinite(value):
        return math.log(value)
    return None


def analyze(path, times, origin, tau, shards):
    path_text = os.fspath(path)
    if "\x00" in path_text:
        return {"ok": False, "error_code": "ERR_DATA"}

    try:
        shard_count = int(shards)
    except (TypeError, ValueError):
        return {"ok": False, "error_code": "ERR_SPEC"}
    if shard_count < 1:
        return {"ok": False, "error_code": "ERR_SPEC"}
    size_t_max = (1 << (8 * ct.sizeof(ct.c_size_t))) - 1
    shard_argument = min(shard_count, size_t_max)

    query_count = len(times)
    query_array = None
    if query_count:
        query_array = (ct.c_double * query_count)(
            *[float(value) for value in times]
        )

    result = SurvResult()
    try:
        status = NATIVE.surv_analyze(
            os.fsencode(path_text),
            query_array,
            query_count,
            float(origin),
            float(tau),
            shard_argument,
            ct.byref(result),
        )
        if status != 0:
            return {"ok": False, "error_code": _ERROR_CODES.get(status, "ERR_DATA")}

        groups = []
        for group_index in range(result.group_count):
            label = int(result.groups[group_index])
            survival = [
                float(result.survival[group_index * query_count + j])
                for j in range(query_count)
            ]
            stderr = [
                float(result.stderr_values[group_index * query_count + j])
                for j in range(query_count)
            ]
            groups.append({
                "group": label,
                "survival": survival,
                "log_survival": [_log_survival(value) for value in survival],
                "stderr": stderr,
                "rmst": float(result.rmst[group_index]),
            })

        report = {
            "ok": True,
            "rows": int(result.rows),
            "times": times,
            "origin": origin,
            "tau": tau,
            "groups": groups,
            "logrank": {
                "chi2": float(result.chi2),
                "df": int(result.df),
            },
        }
    finally:
        NATIVE.surv_result_free(ct.byref(result))

    return report
