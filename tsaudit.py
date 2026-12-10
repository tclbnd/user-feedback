"""Command-line audit of weighted time series."""
import argparse
import ctypes
import json
import math
import os
import resource
import stat
import struct
import sys
import tempfile
import time
from pathlib import Path

MAX_LAG = 256
INT64_MAX = (1 << 63) - 1
ERROR_CODES = (None, "ERR_IO", "ERR_FORMAT", "ERR_ARGUMENT", "ERR_LAG_CAP",
               "ERR_SHARDS", "ERR_RANGE", "ERR_MEMORY")

INT = ctypes.c_int
INT64 = ctypes.c_int64
DOUBLE = ctypes.c_double
PATH = ctypes.c_char_p


class Acf(ctypes.Structure):
    _fields_ = [("rows", INT64), ("shards", INT64),
                ("acf", DOUBLE * (MAX_LAG + 1)), ("autocov", DOUBLE * (MAX_LAG + 1))]


class Ewma(ctypes.Structure):
    _fields_ = [("rows", INT64), ("shards", INT64), ("mean", DOUBLE),
                ("variance", DOUBLE), ("stddev", DOUBLE)]


class Season(ctypes.Structure):
    _fields_ = [("rows", INT64), ("period", INT64), ("season_r2", DOUBLE)]


class TaskError(Exception):
    pass


def check(status):
    if status:
        raise TaskError(ERROR_CODES[status])


def bind(library, name, *argtypes, result=INT):
    function = getattr(library, name)
    function.argtypes = argtypes
    function.restype = result
    return function


class Core:
    def __init__(self):
        library = ctypes.CDLL(str(Path(__file__).resolve().with_name("libtscore.dylib")))
        self.generate = bind(library, "ts_generate", PATH, INT64, INT64, ctypes.c_uint64,
                             DOUBLE, DOUBLE, DOUBLE, DOUBLE)
        pointer = ctypes.c_void_p
        self.row_check = bind(library, "ts_row_check", DOUBLE, DOUBLE)
        self.open = bind(library, "ts_acc_open", INT, INT, INT64, INT64, DOUBLE,
                         ctypes.POINTER(pointer))
        self.push = bind(library, "ts_acc_push", pointer, DOUBLE, DOUBLE)
        self.lag = bind(library, "ts_acc_lag", pointer, INT)
        self.pair = bind(library, "ts_acc_pair", pointer, DOUBLE, DOUBLE, DOUBLE, DOUBLE,
                         result=None)
        self.read = bind(library, "ts_acc_read", pointer, pointer)
        self.close = bind(library, "ts_acc_close", pointer, result=None)

    def load(self, path):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise TaskError("ERR_FORMAT")
                header = stream.read(24)
                if len(header) != 24:
                    raise TaskError("ERR_FORMAT")
                magic, rows, period = struct.unpack("<8sqq", header)
                if magic != b"TSER0001" or rows <= 0 or period <= 0 or info.st_size != 24 + 16 * rows:
                    raise TaskError("ERR_FORMAT")
                payload = stream.read()
        except OSError as exc:
            raise TaskError("ERR_IO") from exc
        except MemoryError as exc:
            raise TaskError("ERR_MEMORY") from exc
        if len(payload) != 16 * rows:
            raise TaskError("ERR_FORMAT")
        try:
            data = []
            for weight, value in struct.iter_unpack("<dd", payload):
                check(self.row_check(weight, value))
                data.append((weight, value))
        except MemoryError as exc:
            raise TaskError("ERR_MEMORY") from exc
        return data

    def run(self, op, rows, first, second):
        context = ctypes.c_void_p()
        if op == "acf":
            out = Acf()
            check(self.open(0, 0, len(rows), second, 0.0, ctypes.byref(context)))
        elif op == "ewma":
            out = Ewma()
            check(self.open(1, 0, len(rows), second, first, ctypes.byref(context)))
        else:
            out = Season()
            check(self.open(2, 0, len(rows), first, 0.0, ctypes.byref(context)))
        try:
            for weight, value in rows:
                check(self.push(context, weight, value))
            if op == "acf":
                self.scan_lags(context, rows, first, second)
            check(self.read(context, ctypes.byref(out)))
            return out
        finally:
            self.close(context)


    def scan_lags(self, context, rows, max_lag, shards):
        base, remainder = divmod(len(rows), shards)
        for lag in range(1, max_lag + 1):
            check(self.lag(context, lag))
            start = 0
            for shard in range(shards):
                end = start + base + (shard < remainder)
                for i in range(start, end - lag):
                    lw, lx = rows[i]
                    rw, rx = rows[i + lag]
                    self.pair(context, lw, lx, rw, rx)
                start = end


def integer(value, minimum=1, maximum=INT64_MAX):
    if type(value) is not int or not minimum <= value <= maximum:
        raise TaskError("ERR_ARGUMENT")
    return value


def number(value):
    if type(value) not in (int, float):
        raise TaskError("ERR_ARGUMENT")
    try:
        result = float(value)
    except OverflowError as exc:
        raise TaskError("ERR_ARGUMENT") from exc
    if not math.isfinite(result):
        raise TaskError("ERR_ARGUMENT")
    return result


def arguments(task, directory):
    op = task.get("op")
    if op not in ("acf", "ewma", "season"):
        raise TaskError("ERR_OP")
    path = task.get("path")
    if not isinstance(path, str) or not path or "\0" in path:
        raise TaskError("ERR_ARGUMENT")
    try:
        path = os.fsencode(directory / path)
    except UnicodeEncodeError as exc:
        raise TaskError("ERR_ARGUMENT") from exc

    if op == "acf":
        lag = task.get("max_lag")
        if type(lag) is int and lag > MAX_LAG:
            raise TaskError("ERR_LAG_CAP")
        return path, integer(lag, 0, MAX_LAG), integer(task.get("shards", 1))
    if op == "ewma":
        alpha = number(task.get("alpha"))
        if not 0 < alpha < 1:
            raise TaskError("ERR_ARGUMENT")
        return path, alpha, integer(task.get("shards", 1))
    return path, integer(task.get("period")), None


def result_json(op, first, out):
    result = {"op": op, "ok": True, "rows": out.rows}
    if op == "acf":
        return dict(result, max_lag=first, shards=out.shards,
                    acf=out.acf[:first + 1], autocov=out.autocov[:first + 1])
    if op == "ewma":
        return dict(result, alpha=first, shards=out.shards, mean=out.mean,
                    variance=out.variance, stddev=out.stddev)
    return dict(result, period=out.period, season_r2=out.season_r2)


def failure(task, exc):
    op = task.get("op")
    return {"op": op if isinstance(op, str) else None, "ok": False, "error_code": str(exc)}


def run_jobs(core, tasks, directory):
    prepared = []
    for task in tasks:
        start = time.perf_counter()
        try:
            path, first, second = arguments(task, directory)
            data = core.load(path)
            entry = (task, first, second, data, None)
        except TaskError as exc:
            entry = (task, None, None, None, failure(task, exc))
        prepared.append((entry, time.perf_counter() - start))

    results = []
    durations = []
    for (task, first, second, rows, result), load_time in prepared:
        start = time.perf_counter()
        if result is None:
            try:
                out = core.run(task["op"], rows, first, second)
                result = result_json(task["op"], first, out)
            except TaskError as exc:
                result = failure(task, exc)
        results.append(result)
        durations.append(load_time + time.perf_counter() - start)
    return results, durations


def read_spec(path):
    with path.open(encoding="utf-8") as stream:
        spec = json.load(stream)
    if not isinstance(spec, dict):
        raise ValueError("expected a task object or a task list envelope")
    if "tasks" not in spec:
        return None, [spec], True
    name, tasks = spec.get("name", ""), spec["tasks"]
    if not isinstance(name, str) or not isinstance(tasks, list) or not all(
            isinstance(task, dict) for task in tasks):
        raise ValueError("expected a string name and an array of task objects")
    return name, tasks, False


def generate(core, path, rows, period, seed, offset=0.0, scale=1.0, weight_scale=1.0, trend=0.0):
    check(core.generate(os.fsencode(path), integer(rows, maximum=(INT64_MAX - 24) // 16),
                        integer(period), integer(seed, 0, (1 << 64) - 1),
                        number(offset), number(scale), number(weight_scale), number(trend)))


def bench(core, rows, period):
    with tempfile.TemporaryDirectory(prefix="tsaudit-") as scratch:
        directory = Path(scratch)
        start = time.perf_counter()
        generate(core, directory / "series.bin", rows, period, 7309)
        generation = time.perf_counter() - start
        tasks = [
            {"op": "acf", "path": "series.bin", "max_lag": 64, "shards": shards}
            for shards in (1, 16, 128)
        ] + [
            {"op": "ewma", "path": "series.bin", "alpha": 0.003, "shards": shards}
            for shards in (1, 32)
        ] + [{"op": "season", "path": "series.bin", "period": period}]
        start = time.perf_counter()
        results, durations = run_jobs(core, tasks, directory)
        elapsed = time.perf_counter() - start
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if sys.platform != "darwin":
            rss *= 1024
    summaries = []
    for task, item, seconds in zip(tasks, results, durations):
        summary = {key: value for key, value in task.items() if key != "path"}
        summary.update(seconds=seconds, ok=item["ok"])
        if not item["ok"]:
            summary["error_code"] = item["error_code"]
        elif item["op"] == "acf":
            summary.update(shards=item["shards"], lag1=item["acf"][1], lag64=item["acf"][64])
        elif item["op"] == "ewma":
            summary.update(shards=item["shards"], mean=item["mean"], variance=item["variance"])
        else:
            summary["season_r2"] = item["season_r2"]
        summaries.append(summary)
    return {"ok": all(item["ok"] for item in results), "rows": rows, "period": period,
            "generation_seconds": generation, "seconds": elapsed, "rss_bytes": rss,
            "tasks": summaries}


def emit(data):
    print(json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    gen = commands.add_parser("gen")
    gen.add_argument("path", type=Path)
    gen.add_argument("--rows", type=int, required=True)
    gen.add_argument("--period", type=int, required=True)
    gen.add_argument("--seed", type=int, required=True)
    gen.add_argument("--offset", type=float, default=0.0)
    gen.add_argument("--scale", type=float, default=1.0)
    gen.add_argument("--weight-scale", type=float, default=1.0)
    gen.add_argument("--trend", type=float, default=0.0)
    audit = commands.add_parser("audit")
    audit.add_argument("spec", type=Path)
    benchmark = commands.add_parser("bench")
    benchmark.add_argument("--rows", type=int, default=300000)
    benchmark.add_argument("--period", type=int, default=24)
    args = parser.parse_args()
    if args.command == "audit":
        try:
            name, tasks, single = read_spec(args.spec)
        except (ValueError, OSError, RecursionError) as exc:
            print(f"BAD_SPEC: {exc}", file=sys.stderr)
            return 2
    try:
        core = Core()
    except OSError as exc:
        print(f"ERR_LIBRARY: {exc}", file=sys.stderr)
        return 3
    try:
        if args.command == "gen":
            generate(core, args.path, args.rows, args.period, args.seed, args.offset,
                     args.scale, args.weight_scale, args.trend)
            emit({"ok": True, "rows": args.rows, "period": args.period, "path": str(args.path)})
            return 0
        if args.command == "bench":
            data = bench(core, args.rows, args.period)
            emit(data)
            return int(not data["ok"])
        results, _ = run_jobs(core, tasks, args.spec.parent)
        ok = all(item["ok"] for item in results)
        emit(results[0] if single else {"name": name, "ok": ok, "tasks": results})
        return int(not ok)
    except TaskError as exc:
        emit({"ok": False, "error_code": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
