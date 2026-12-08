import argparse
import ctypes
import json
import math
import os
import random
import resource
import struct
import sys
import tempfile
import time
from pathlib import Path

MAGIC = b"RBMAT001"
HEADER = struct.Struct("<8sqq")
LIB = Path(__file__).resolve().with_name("librobcore.dylib")


def generate(path, rows, cols, seed, offset_x=0.0, offset_y=0.0,
             scale_x=1.0, scale_y=1.0, weight_scale=1.0, outliers=0.0):
    if not (0 < rows < 2**63 and 0 < cols < 2**63):
        raise ValueError("rows and cols must be positive signed 64-bit integers")
    values = (offset_x, offset_y, scale_x, scale_y, weight_scale, outliers)
    if not all(map(math.isfinite, values)) or scale_x == 0 or scale_y == 0:
        raise ValueError("generation requires finite values and nonzero scales")
    if weight_scale <= 0 or not 0 <= outliers <= 1:
        raise ValueError("invalid weight scale or outlier fraction")
    rng = random.Random(seed)
    draw = rng.random
    truth = [(-1)**j * (0.75 + 0.125 * (j % 7)) for j in range(cols)]
    drift_sign = [(-1)**j for j in range(cols)]
    pack = struct.Struct(f"<{cols + 2}d").pack
    contaminated = int(rows * outliers)
    last = 0
    with path.open("wb", buffering=256 * 1024) as stream:
        stream.write(HEADER.pack(MAGIC, rows, cols))
        for i in range(rows):
            drift = 2.0 * (i / rows - 0.5)
            x = [4.0 * draw() - 2.0 + sign * drift for sign in drift_sign]
            y = 2.5 + sum(a * b for a, b in zip(truth, x)) + 0.24 * (draw() - 0.5)
            weight = (0.5 + 2.0 * draw()) * weight_scale
            count = ((i + 1) * contaminated) // rows
            if count != last:
                y += math.copysign(300.0, x[0])
            last = count
            stream.write(pack(weight, offset_y + scale_y * y,
                              *(offset_x + scale_x * value for value in x)))
    return {"path": str(path), "rows": rows, "cols": cols}


def load_core():
    core = ctypes.CDLL(str(LIB))
    ptr = ctypes.POINTER(ctypes.c_double)
    core.rb_acc_new.argtypes = [ctypes.c_size_t]
    core.rb_acc_new.restype = ctypes.c_void_p
    core.rb_acc_free.argtypes = [ctypes.c_void_p]
    core.rb_acc_free.restype = None
    core.rb_acc_add.argtypes = [ctypes.c_void_p, ptr]
    core.rb_acc_add.restype = ctypes.c_int
    core.rb_acc_fit.argtypes = [ctypes.c_void_p, ptr, ptr]
    core.rb_acc_fit.restype = ctypes.c_int
    return core


def read_matrix(path):
    with path.open("rb") as stream:
        head = stream.read(HEADER.size)
        if len(head) != HEADER.size:
            raise ValueError("BAD_MATRIX")
        magic, rows, cols = HEADER.unpack(head)
        if magic != MAGIC or rows < 1 or cols < 1:
            raise ValueError("BAD_MATRIX")
        stride = cols + 2
        if os.fstat(stream.fileno()).st_size != HEADER.size + rows * stride * 8:
            raise ValueError("BAD_MATRIX")
        payload = stream.read()
    values = struct.unpack(f"<{rows * stride}d", payload)
    matrix = [values[i:i + stride] for i in range(0, len(values), stride)]
    return matrix, cols


def raw_fit(core, rows, cols, model=None, delta=0.0):
    acc = core.rb_acc_new(cols)
    if not acc:
        raise MemoryError("ALLOCATION_FAILED")
    record = ctypes.c_double * (cols + 2)
    result = (ctypes.c_double * (cols + 1))()
    weight = ctypes.c_double()
    try:
        for row in rows:
            record_weight = row[0]
            if model is not None:
                error = abs(row[1] - predict(model, row))
                if error > delta:
                    record_weight *= math.sqrt(delta / error)
            if core.rb_acc_add(acc, record(record_weight, *row[1:])):
                raise ValueError("BAD_DATA")
        if core.rb_acc_fit(acc, result, ctypes.byref(weight)):
            raise ValueError("SINGULAR")
        return list(result), weight.value
    finally:
        core.rb_acc_free(acc)


def predict(model, row):
    return model[0] + sum(a * b for a, b in zip(model[1:], row[2:]))


def reduce_shards(core, matrix, shards):
    rows = len(matrix)
    size, extra = divmod(rows, shards)
    total_weight = 0.0
    params = [0.0] * (len(matrix[0]) - 1)
    start = 0
    for shard in range(shards):
        end = start + size + (shard < extra)
        partition = matrix[start:end]
        estimate, weight = raw_fit(core, partition, len(partition[0]) - 2)
        for j, value in enumerate(estimate):
            params[j] += weight * value
        total_weight += weight
        start = end
    return [value / total_weight for value in params]


def scores(model, matrix):
    anchor = matrix[0][1]
    weight = first = second = sse = error_sum = 0.0
    for row in matrix:
        w, y = row[:2]
        rel = y - anchor
        error = y - predict(model, row)
        weight += w
        first += w * rel
        second += w * rel * rel
        sse += w * error * error
        error_sum += w * error
    tss = second - first * first / weight
    r2 = 1.0 - sse / tss if tss > 0.0 else float(sse == 0.0)
    return r2, math.sqrt(sse / (weight - 1.0)), error_sum / weight


def fit(core, path, shards, delta, max_iter):
    matrix, cols = read_matrix(path)
    if len(matrix) <= cols:
        raise ValueError("BAD_DATA")
    model = reduce_shards(core, matrix, shards)
    iterations, converged = 0, delta == 0.0
    if delta > 0.0:
        for iterations in range(1, max_iter + 1):
            updated, _ = raw_fit(core, matrix, cols, model, delta)
            converged = max(abs(a - b) for a, b in zip(updated, model)) <= 1e-10
            model = updated
            if converged:
                break
    r2, rmse, residual_mean = scores(model, matrix)
    if not all(math.isfinite(value) for value in [*model, r2, rmse, residual_mean]):
        raise ValueError("BAD_DATA")
    return (len(matrix), cols, model[0], model[1:], r2, rmse, residual_mean,
            iterations, converged)


def positive_int(value, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("expected a positive integer")
    if maximum is not None and value > maximum:
        raise ValueError("integer out of range")
    return value


def run_task(core, base, task):
    try:
        op = task["op"]
        path = base / task["path"]
        if op == "ols":
            shards = min(positive_int(task.get("shards", 1)), 2**63 - 1)
            delta, max_iter = 0.0, 0
        elif op == "huber":
            shards = 1
            delta = float(task["delta"])
            if not math.isfinite(delta) or delta <= 0.0:
                raise ValueError("delta must be positive and finite")
            max_iter = positive_int(task.get("max_iter", 50), 2**31 - 1)
        else:
            raise ValueError("UNKNOWN_OP")
        rows, cols, intercept, coef, r2, rmse, residual_mean, iterations, converged = fit(
            core, path, shards, delta, max_iter
        )
        result = dict(ok=True, rows=rows, cols=cols, intercept=intercept, coef=coef,
                      r2=r2, rmse=rmse, residual_mean=residual_mean)
        if op == "huber":
            result.update(iterations=iterations, converged=converged)
        return result
    except (KeyError, TypeError, ValueError, OSError, OverflowError, MemoryError) as exc:
        return {"ok": False, "error": str(exc)}


def audit(path):
    spec = json.loads(path.read_text(encoding="utf-8"))
    core, base = load_core(), path.resolve().parent
    if "tasks" in spec:
        if not isinstance(spec["tasks"], list):
            raise ValueError("tasks must be a list")
        results = [run_task(core, base, task) for task in spec["tasks"]]
        print(json.dumps({"name": spec.get("name", ""), "tasks": results}, allow_nan=False))
        return int(any(not item["ok"] for item in results))
    result = run_task(core, base, spec)
    print(json.dumps(result, allow_nan=False))
    return int(not result["ok"])


def bench(rows, cols):
    core = load_core()
    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder)
        name = "matrix.bin"
        generate(base / name, rows, cols, 404, outliers=0.05)
        tasks = [{"op": "ols", "path": name, "shards": k} for k in (1, 16, 128)]
        tasks.append({"op": "huber", "path": name, "delta": 0.35, "max_iter": 30})
        results = []
        start = time.perf_counter()
        for task in tasks:
            before = time.perf_counter()
            result = run_task(core, base, task)
            results.append({**task, **result, "seconds": round(time.perf_counter() - before, 6)})
        elapsed = time.perf_counter() - start
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform != "darwin":
        rss *= 1024
    ok = all(task["ok"] for task in results)
    print(json.dumps(dict(ok=ok, rows=rows, cols=cols, seconds=round(elapsed, 6),
                          max_rss=rss, tasks=results), allow_nan=False))
    return int(not ok)


def main():
    parser = argparse.ArgumentParser(prog="robreg")
    commands = parser.add_subparsers(dest="command", required=True)
    gen = commands.add_parser("gen")
    gen.add_argument("path", type=Path)
    gen.add_argument("--rows", required=True, type=int)
    gen.add_argument("--cols", required=True, type=int)
    gen.add_argument("--seed", required=True, type=int)
    for key, default in (("offset-x", 0.0), ("offset-y", 0.0), ("scale-x", 1.0),
                         ("scale-y", 1.0), ("weight-scale", 1.0), ("outliers", 0.0)):
        gen.add_argument("--" + key, default=default, type=float)
    commands.add_parser("audit").add_argument("path", type=Path)
    benchmark = commands.add_parser("bench")
    benchmark.add_argument("--rows", default=250000, type=int)
    benchmark.add_argument("--cols", default=10, type=int)
    args = parser.parse_args()
    try:
        if args.command == "audit":
            return audit(args.path)
        if args.command == "bench":
            return bench(args.rows, args.cols)
        options = vars(args).copy()
        del options["command"]
        print(json.dumps(generate(**options)))
        return 0
    except (ValueError, TypeError, OSError, OverflowError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
