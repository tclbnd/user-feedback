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

    class CalResult(c.Structure):
        _fields_ = [
            ("rows", c.c_uint64),
            ("brier", c.c_double),
            ("log_loss", c.c_double),
            ("ece_width", c.c_double),
            ("ece_frequency", c.c_double),
            ("roc_auc", c.c_double),
            ("pr_auc", c.c_double),
        ]

    library_path = os.path.join(
        os.path.dirname(os.path.realpath(__file__)), "libcalcore.dylib"
    )
    lib = c.CDLL(library_path)
    lib.cal_bins.argtypes = [c.c_size_t]
    lib.cal_bins.restype = c.c_int
    lib.cal_evaluate_file.argtypes = [
        c.c_char_p,
        c.c_size_t,
        c.c_size_t,
        c.c_double,
        c.POINTER(CalResult),
    ]
    lib.cal_evaluate_file.restype = c.c_int

    status = lib.cal_bins(bins)
    if status:
        raise EvaluationError(ERRORS[status])

    result = CalResult()
    status = lib.cal_evaluate_file(
        os.fsencode(path), bins, shards, float(eps), c.byref(result)
    )
    if status:
        raise EvaluationError(ERRORS[status])

    def optional_float(value):
        return value if math.isfinite(value) else None

    return {
        "rows": int(result.rows),
        "brier": result.brier,
        "log_loss": result.log_loss,
        "ece_width": result.ece_width,
        "ece_frequency": result.ece_frequency,
        "roc_auc": optional_float(result.roc_auc),
        "pr_auc": optional_float(result.pr_auc),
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
    import resource
    import subprocess
    import tempfile
    import time

    with tempfile.TemporaryDirectory(dir=".") as directory:
        path = os.path.join(directory, "samples.bin")
        generate(path, rows, 2026)

        started = time.perf_counter()
        run = subprocess.run(
            [sys.executable, "-B", __file__, "eval",
             os.fspath(path), "--bins", "32", "--shards", "64"],
            capture_output=True, text=True,
        )
        elapsed = time.perf_counter() - started
        if run.returncode:
            raise EvaluationError(run.stdout.strip() or run.stderr.strip())

        # ru_maxrss is reported in bytes on macOS and kilobytes on Linux.
        max_rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        if sys.platform.startswith("linux"):
            max_rss *= 1024
        evaluation = json.loads(run.stdout)

    return {"seconds": elapsed, "max_rss": max_rss, "evaluation": evaluation}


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
