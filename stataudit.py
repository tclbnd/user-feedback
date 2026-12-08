#!/usr/bin/env python3
"""stataudit — weighted observation stream auditing CLI."""
import ctypes
import json
import math
import os
import resource
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LIB_PATH = ROOT / "libstatcore.dylib"
MAGIC = b"SCSTREAM"
HEADER_BYTES = 16

USAGE = (
    "usage: stataudit.py gen <out.bin> --rows N [--seed S] [--offset X]"
    " [--scale C] [--weight-scale C]\n"
    "       stataudit.py audit <spec.json>\n"
    "       stataudit.py bench [--rows N] [--shards S]\n"
)


class Acc(ctypes.Structure):
    _fields_ = [
        ("n", ctypes.c_longlong),
        ("w", ctypes.c_double),
        ("w2", ctypes.c_double),
        ("sum_wx", ctypes.c_double),
        ("sum_wxx", ctypes.c_double),
        ("mean", ctypes.c_double),
        ("m2", ctypes.c_double),
        ("origin", ctypes.c_double),
        ("shift_mean", ctypes.c_double),
    ]


class Summary(ctypes.Structure):
    _fields_ = [
        ("count", ctypes.c_longlong),
        ("weight_sum", ctypes.c_double),
        ("weight_sq_sum", ctypes.c_double),
        ("mean", ctypes.c_double),
        ("variance", ctypes.c_double),
        ("neff", ctypes.c_double),
        ("shards", ctypes.c_size_t),
    ]


def load_core():
    if not LIB_PATH.is_file():
        sys.stderr.write("shared library missing; run `make` first\n")
        raise SystemExit(3)
    lib = ctypes.CDLL(str(LIB_PATH))
    lib.sc_acc_init.argtypes = [ctypes.POINTER(Acc)]
    lib.sc_acc_init.restype = None
    lib.sc_acc_push.argtypes = [ctypes.POINTER(Acc), ctypes.c_double, ctypes.c_double]
    lib.sc_acc_push.restype = ctypes.c_int
    for name in ("sc_acc_mean", "sc_acc_variance", "sc_acc_neff"):
        fn = getattr(lib, name)
        fn.argtypes = [ctypes.POINTER(Acc)]
        fn.restype = ctypes.c_double
    lib.sc_log_softmax.argtypes = [
        ctypes.POINTER(ctypes.c_double), ctypes.c_size_t, ctypes.POINTER(ctypes.c_double),
    ]
    lib.sc_log_softmax.restype = ctypes.c_int
    lib.sc_robust_scale.argtypes = [ctypes.POINTER(ctypes.c_double), ctypes.c_size_t]
    lib.sc_robust_scale.restype = ctypes.c_double
    lib.sc_summarize_stream.argtypes = [
        ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(Summary),
    ]
    lib.sc_summarize_stream.restype = ctypes.c_int
    lib.sc_robust_scale_files.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_double),
    ]
    lib.sc_robust_scale_files.restype = ctypes.c_int
    lib.sc_gen_stream.argtypes = [
        ctypes.c_char_p, ctypes.c_longlong, ctypes.c_ulonglong,
        ctypes.c_double, ctypes.c_double, ctypes.c_double,
    ]
    lib.sc_gen_stream.restype = ctypes.c_int
    return lib


def bad_spec(message):
    sys.stderr.write("BAD_SPEC: %s\n" % message)
    raise SystemExit(2)


def need(mapping, key, kind, label):
    if not isinstance(mapping, dict) or key not in mapping:
        bad_spec("%s missing %s" % (label, key))
    value = mapping[key]
    if not isinstance(value, kind) or isinstance(value, bool):
        bad_spec("%s.%s has wrong type" % (label, key))
    return value


def finite(*values):
    for v in values:
        if v != v or v in (float("inf"), float("-inf")):
            return False
    return True


def resolve(base, name, label):
    if not isinstance(name, str) or not name:
        bad_spec("%s.path must be a non-empty string" % label)
    return (base / name).resolve()


def summarise(lib, path, shards):
    """Return the globally merged summary computed by the streaming C core."""
    summary = Summary()
    path_bytes = os.fsencode(os.fspath(path))
    rc = lib.sc_summarize_stream(
        path_bytes, ctypes.c_size_t(shards), ctypes.byref(summary)
    )
    if rc != 0 or summary.count < 2:
        return None
    return {
        "count": int(summary.count),
        "weight_sum": float(summary.weight_sum),
        "mean": float(summary.mean),
        "variance": float(summary.variance),
        "neff": float(summary.neff),
    }


def task_summary(lib, base, task, label):
    path = resolve(base, task.get("path"), label)
    shards = task.get("shards", 1)
    if not isinstance(shards, int) or isinstance(shards, bool) or shards < 1:
        bad_spec("%s.shards must be a positive integer" % label)
    out = summarise(lib, path, shards)
    if out is None:
        return {"op": "summary", "ok": False, "error_code": "BAD_STREAM"}
    if not finite(out["mean"], out["variance"], out["neff"]):
        return {"op": "summary", "ok": False, "error_code": "NOT_FINITE"}
    row = {"op": "summary", "ok": True, "error_code": None, "shards": shards}
    row.update(out)
    return row


def task_dist(lib, task, label):
    logits = need(task, "logits", list, label)
    labels = need(task, "labels", list, label)
    if not logits or len(logits) != len(labels):
        bad_spec("%s.logits and %s.labels must align and be non-empty" % (label, label))
    k = len(logits[0]) if isinstance(logits[0], list) else 0
    if k == 0:
        bad_spec("%s.logits rows must be non-empty lists" % label)
    for row in logits:
        if not isinstance(row, list) or len(row) != k:
            bad_spec("%s.logits must be rectangular" % label)
        for v in row:
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                bad_spec("%s.logits must hold numbers" % label)
    for v in labels:
        if isinstance(v, bool) or not isinstance(v, int):
            bad_spec("%s.labels must hold integers" % label)
    total_ll = 0.0
    total_kl = 0.0
    logk = math.log(k)
    out = (ctypes.c_double * k)()
    for row, label_index in zip(logits, labels):
        if label_index < 0 or label_index >= k:
            return {"op": "dist", "ok": False, "error_code": "BAD_LABEL"}
        zbuf = (ctypes.c_double * k)(*[float(v) for v in row])
        if lib.sc_log_softmax(zbuf, k, out) != 0:
            return {"op": "dist", "ok": False, "error_code": "NOT_FINITE"}
        logs = [out[i] for i in range(k)]
        total_ll += logs[label_index]
        for value in logs:
            total_kl += math.exp(value) * (value + logk)
    rows = len(logits)
    if not finite(total_ll, total_kl):
        return {"op": "dist", "ok": False, "error_code": "NOT_FINITE"}
    return {
        "op": "dist", "ok": True, "error_code": None, "rows": rows, "classes": k,
        "log_likelihood": total_ll, "cross_entropy": -total_ll / rows,
        "kl_uniform": total_kl / rows,
    }


def task_drift(lib, base, task, label):
    path_a = resolve(base, task.get("path"), label)
    path_b = resolve(base, task.get("baseline"), label)
    left = summarise(lib, path_a, 1)
    right = summarise(lib, path_b, 1)
    if left is None or right is None:
        return {"op": "drift", "ok": False, "error_code": "BAD_STREAM"}
    if not finite(left["variance"], right["variance"]):
        return {"op": "drift", "ok": False, "error_code": "NOT_FINITE"}
    spread = math.sqrt(
        max(left["variance"], 0.0) / left["neff"] + max(right["variance"], 0.0) / right["neff"]
    )
    statistic = (left["mean"] - right["mean"]) / (spread + 1e-6)
    scale_value = ctypes.c_double(0.0)
    scale_rc = lib.sc_robust_scale_files(
        os.fsencode(os.fspath(path_a)),
        os.fsencode(os.fspath(path_b)),
        ctypes.byref(scale_value),
    )
    scale = scale_value.value
    if scale_rc != 0 or not finite(statistic, scale):
        return {"op": "drift", "ok": False, "error_code": "NOT_FINITE"}
    return {
        "op": "drift", "ok": True, "error_code": None, "statistic": statistic,
        "robust_scale": scale, "mean_a": left["mean"], "mean_b": right["mean"],
        "var_a": left["variance"], "var_b": right["variance"],
    }


def run_audit(lib, spec_path):
    try:
        spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        bad_spec(str(exc))
    name = need(spec, "name", str, "spec")
    tasks = need(spec, "tasks", list, "spec")
    if not name or not tasks:
        bad_spec("spec.name and spec.tasks must be non-empty")
    base = Path(spec_path).resolve().parent
    results = []
    for index, task in enumerate(tasks):
        label = "tasks[%d]" % index
        op = need(task, "op", str, label)
        if op == "summary":
            results.append(task_summary(lib, base, task, label))
        elif op == "dist":
            results.append(task_dist(lib, task, label))
        elif op == "drift":
            results.append(task_drift(lib, base, task, label))
        else:
            bad_spec("%s.op is unknown" % label)
    report = {"name": name, "ok": all(r["ok"] for r in results), "tasks": results}
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["ok"] else 1


def parse_options(argv, allowed):
    options = {}
    i = 0
    while i < len(argv):
        key = argv[i]
        if not key.startswith("--") or key[2:] not in allowed:
            bad_spec("unknown option %s" % key)
        if i + 1 >= len(argv):
            bad_spec("option %s needs a value" % key)
        options[key[2:]] = argv[i + 1]
        i += 2
    return options


def run_gen(lib, argv):
    if not argv:
        sys.stderr.write(USAGE)
        return 2
    out_path = str(Path(argv[0]).resolve())
    opts = parse_options(argv[1:], {"rows", "seed", "offset", "scale", "weight-scale"})
    try:
        rows = int(opts.get("rows", 100000))
        seed = int(opts.get("seed", 20261208))
        offset = float(opts.get("offset", 0.0))
        scale = float(opts.get("scale", 1.0))
        weight_scale = float(opts.get("weight-scale", 1.0))
    except ValueError as exc:
        bad_spec(str(exc))
    rc = lib.sc_gen_stream(out_path.encode(), rows, seed, offset, scale, weight_scale)
    if rc != 0:
        sys.stderr.write("BAD_STREAM: cannot write %s\n" % out_path)
        return 1
    print(json.dumps({"path": os.path.basename(out_path), "rows": rows, "seed": seed}))
    return 0


def run_bench(lib, argv):
    opts = parse_options(argv, {"rows", "shards"})
    rows = int(opts.get("rows", 500000))
    shards = int(opts.get("shards", 8))
    data = ROOT / "bench_stream.bin"
    lib.sc_gen_stream(str(data).encode(), rows, 20261208, 1000000000.0, 2.5, 1.0)
    start = time.perf_counter()
    out = summarise(lib, data, shards)
    elapsed = time.perf_counter() - start
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024.0 * 1024.0)
    print(json.dumps({
        "rows": rows, "shards": shards, "status": 0 if out else 1,
        "mean": out["mean"] if out else None, "variance": out["variance"] if out else None,
        "seconds": round(elapsed, 4), "max_rss_mb": round(rss, 2),
    }))
    return 0 if out else 1


def main(argv):
    if not argv:
        sys.stderr.write(USAGE)
        return 2
    command = argv[0]
    if command not in ("gen", "audit", "bench"):
        sys.stderr.write(USAGE)
        return 2
    lib = load_core()
    if command == "gen":
        return run_gen(lib, argv[1:])
    if command == "bench":
        return run_bench(lib, argv[1:])
    if len(argv) != 2:
        sys.stderr.write(USAGE)
        return 2
    return run_audit(lib, argv[1])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
