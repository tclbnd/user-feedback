"""Command line for weighted binary evaluation."""
import math
import os
import struct
import sys

RECORD = struct.Struct("<did")
ERRORS = {
    1: "ERR_BIN_CAP",
    2: "ERR_IO",
    3: "ERR_FORMAT",
    4: "ERR_WEIGHT",
    5: "ERR_MEMORY",
}


class EvaluationError(Exception):
    pass


def evaluate(path, bins, shards, eps):
    import ctypes as c

    class Point(c.Structure):
        _fields_ = [
            ("probability", c.c_double),
            ("squared_error", c.c_double),
            ("loss", c.c_double),
        ]

    lib = c.CDLL(os.path.join(os.path.dirname(os.path.realpath(__file__)), "libcalcore.dylib"))
    lib.cal_bins.argtypes = [c.c_size_t]
    lib.cal_point.argtypes = [c.c_double, c.c_int32, c.c_double, c.POINTER(Point)]
    lib.cal_point.restype = None
    status = lib.cal_bins(bins)
    if status:
        raise EvaluationError(ERRORS[status])
    try:
        with open(path, "rb") as stream:
            payload = stream.read()
    except OSError as exc:
        raise EvaluationError("ERR_IO") from exc
    if len(payload) % RECORD.size:
        raise EvaluationError("ERR_FORMAT")
    rows = len(payload) // RECORD.size
    point = Point()
    samples = []
    for index, (score, label, weight) in enumerate(RECORD.iter_unpack(payload)):
        if (not math.isfinite(score) or label not in (0, 1)
                or not math.isfinite(weight) or weight < 0):
            raise EvaluationError("ERR_FORMAT")
        if weight == 0:
            continue
        lib.cal_point(score, label, eps, c.byref(point))
        probability = point.probability
        samples.append({
            "line": index,
            "score": score,
            "label": label,
            "weight": weight,
            "probability": probability,
            "bucket": min(int(probability * bins), bins - 1),
            "square": weight * point.squared_error,
            "loss": weight * point.loss,
            "forecast": weight * probability,
            "observed": weight * label,
        })
    if not samples:
        raise EvaluationError("ERR_WEIGHT")
    del payload

    width_error = squared = loss = total = 0.0
    parts = min(shards, rows)
    for part in range(parts):
        start, end = part * rows // parts, (part + 1) * rows // parts
        mass = sum(s["weight"] for s in samples if start <= s["line"] < end)
        squared += sum(s["square"] for s in samples if start <= s["line"] < end)
        loss += sum(s["loss"] for s in samples if start <= s["line"] < end)
        members = [s for s in samples if start <= s["line"] < end]
        for bucket in range(bins):
            entries = [s for s in members if s["bucket"] == bucket]
            observed = sum(s["observed"] for s in entries)
            forecast = sum(s["forecast"] for s in entries)
            width_error += abs(forecast - observed) / max(mass, 1.0)
        total += mass
    width_error /= shards

    scores = sorted(samples, key=lambda s: s["probability"])
    frequency_error = 0.0
    for bucket in range(bins):
        entries = scores[bucket * len(scores) // bins:(bucket + 1) * len(scores) // bins]
        frequency_error += abs(sum(s["forecast"] - s["observed"] for s in entries))
    frequency_error /= max(total, 1.0)

    positive = sum(s["weight"] for s in scores if s["label"])
    negative = sum(s["weight"] for s in scores if not s["label"])
    roc = pr = tp = fp = 0.0
    previous_precision = 1.0
    for sample in reversed(scores):
        weight = sample["weight"]
        dt = weight if sample["label"] else 0.0
        df = weight if not sample["label"] else 0.0
        roc += df * tp
        tp += dt
        fp += df
        precision = tp / (tp + fp)
        pr += dt * (previous_precision + precision) / 2
        previous_precision = precision
    product = positive * negative
    return {
        "rows": rows,
        "brier": squared / max(total, 1.0),
        "log_loss": loss / max(total, 1.0),
        "ece_width": width_error,
        "ece_frequency": frequency_error,
        "roc_auc": roc / product if product else None,
        "pr_auc": pr / positive if positive else None,
    }


def generate(path, rows, seed):
    import random

    rng = random.Random(seed)
    with open(path, "wb", buffering=256 * 1024) as stream:
        for i in range(rows):
            score = (rng.random() - 0.5) * 20
            if i % 4 == 0:
                score = (i % 37 - 18) / 4
            label = int(rng.random() < (0.72 if score > 0 else 0.28))
            weight = 0.25 + rng.randrange(1, 90) / 16
            stream.write(RECORD.pack(score, label, weight))
    return {"path": str(path), "rows": rows}


def benchmark(rows):
    import json
    import re
    import subprocess
    import tempfile
    import time

    with tempfile.TemporaryDirectory(dir=".") as directory:
        path = os.path.join(directory, "samples.bin")
        generate(path, rows, 2026)
        mac = sys.platform == "darwin"
        timer = ["-l"] if mac else ["-f", "%M"]
        started = time.perf_counter()
        run = subprocess.run(
            ["/usr/bin/time", *timer, sys.executable, "-B", __file__, "eval",
             os.fspath(path), "--bins", "32", "--shards", "64"],
            capture_output=True, text=True,
        )
        elapsed = time.perf_counter() - started
        if run.returncode:
            raise EvaluationError(run.stdout.strip() or run.stderr.strip())
        rss = (int(re.search(r"(\d+)\s+maximum resident set size", run.stderr)[1])
               if mac else 1024 * int(run.stderr.strip()))
    return {"seconds": elapsed, "max_rss": rss, "evaluation": json.loads(run.stdout)}


USAGE = {
    "eval": "calstat.py eval <input.bin> [--bins 16] [--shards 1] [--eps 0]",
    "gen": "calstat.py gen <out.bin> [--rows 400000] [--seed 2026]",
    "bench": "calstat.py bench [--rows 400000]",
}


def positive(value):
    number = int(value)
    if not 0 < number <= sys.maxsize:
        raise ValueError("expected a positive machine-sized integer")
    return number


def probability_floor(value):
    number = float(value)
    if not 0 <= number <= 0.5:
        raise ValueError("expected a probability from 0 to 0.5")
    return number


def main(argv):
    import getopt

    if argv == ["--help"] or argv == ["-h"]:
        print("\n".join(USAGE.values()))
        return 0
    if not argv or argv[0] not in USAGE:
        print("Expected a command: eval, gen, or bench.", file=sys.stderr)
        return 2

    command = argv[0]
    defaults = {
        "eval": {"bins": (positive, 16), "shards": (positive, 1),
                 "eps": (probability_floor, 0.0)},
        "gen": {"rows": (positive, 400000), "seed": (int, 2026)},
        "bench": {"rows": (positive, 400000)},
    }[command]
    try:
        options, paths = getopt.gnu_getopt(argv[1:], "h", ["help", *(key + "=" for key in defaults)])
        if ("-h", "") in options or ("--help", "") in options:
            print(USAGE[command])
            return 0
        if len(paths) != (0 if command == "bench" else 1):
            raise ValueError(USAGE[command])
        values = {name: value for name, (_, value) in defaults.items()}
        for option, value in options:
            name = option[2:]
            values[name] = defaults[name][0](value)
    except (ValueError, getopt.GetoptError) as exc:
        print(exc, file=sys.stderr)
        return 2

    try:
        if command == "eval":
            result = evaluate(paths[0], **values)
            for name, value in result.items():
                if isinstance(value, float) and not math.isfinite(value):
                    result[name] = None
            result.update(ok=True, bins=values["bins"], shards=values["shards"])
        elif command == "gen":
            result = generate(paths[0], **values)
        else:
            result = benchmark(**values)
    except (EvaluationError, OSError, MemoryError) as exc:
        code = str(exc) if isinstance(exc, EvaluationError) else (
            "ERR_MEMORY" if isinstance(exc, MemoryError) else "ERR_IO"
        )
        emit({"ok": False, "error": code})
        return 1
    emit(result)
    return 0


def emit(result):
    import json

    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
