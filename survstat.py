"""Command line and record generation for survstat."""
import json
import math
import os
import struct
import sys

RECORD = struct.Struct("<diid")
LOCAL = os.path.dirname(os.path.abspath(__file__))


def generate(path, rows, seed, groups):
    import random

    rng = random.Random(seed)
    with open(path, "wb") as stream:
        for _ in range(rows):
            group = rng.randrange(groups)
            tick = rng.randrange(16384)
            event = int(rng.randrange(8) < 6 - group % 3)
            weight = 0.5 + rng.randrange(8) / 8
            stream.write(RECORD.pack(tick * 0.25, event, group, weight))


def finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError
    number = float(value)
    if not math.isfinite(number):
        raise ValueError
    return number


def calculation(config, base):
    from engine import analyze

    try:
        if not isinstance(config, dict) or not isinstance(config["path"], str):
            raise ValueError
        if not isinstance(config["times"], list):
            raise ValueError
        times = [finite(value) for value in config["times"]]
        origin = finite(config.get("origin", 0))
        tau = finite(config["tau"])
        shards = config.get("shards", 1)
        if type(shards) is not int or shards < 1 or origin > tau:
            raise ValueError
        data_path = os.path.join(os.fspath(base), config["path"])
        return analyze(data_path, times, origin, tau, min(shards, sys.maxsize))
    except (KeyError, ValueError, OverflowError):
        return {"ok": False, "error_code": "ERR_SPEC"}
    except OSError:
        return {"ok": False, "error_code": "ERR_DATA"}
    except MemoryError:
        return {"ok": False, "error_code": "ERR_RESOURCE"}


def reject_constant(value):
    raise ValueError(value)


def audit(path):
    path_text = os.fspath(path)
    try:
        with open(path_text, "r", encoding="utf-8") as stream:
            config = json.load(stream, parse_constant=reject_constant)
    except (OSError, ValueError):
        return 2
    base = os.path.dirname(os.path.abspath(path_text))
    if isinstance(config, dict) and "tasks" in config:
        if not isinstance(config["tasks"], list) or not isinstance(config.get("name"), (str, type(None))):
            return 2
        results = [calculation(task, base) for task in config["tasks"]]
        result = {"name": config.get("name"), "tasks": results}
    else:
        results = [calculation(config, base)]
        result = results[0]
    print(json.dumps(result, allow_nan=False, separators=(",", ":")))
    return int(any(not task["ok"] for task in results))


def timed_audit(spec):
    import resource
    import subprocess
    import time

    command = [sys.executable, "-B", os.path.join(LOCAL, "survstat.py"),
               "audit", str(spec)]
    start = time.perf_counter()
    process = subprocess.run(command, text=True, capture_output=True)
    seconds = time.perf_counter() - start
    if process.returncode != 0:
        raise subprocess.CalledProcessError(
            process.returncode, command, process.stdout, process.stderr
        )

    max_rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    if sys.platform == "darwin":
        rss_bytes = max_rss
    else:
        rss_bytes = max_rss * 1024
    return json.loads(process.stdout), seconds, rss_bytes / (1024 * 1024)


def bench(rows):
    import tempfile

    with tempfile.TemporaryDirectory(dir=LOCAL) as folder:
        data_path = os.path.join(folder, "stream.bin")
        spec_path = os.path.join(folder, "work.json")
        generate(data_path, rows, 73, 4)
        config = {"path": "stream.bin", "times": list(range(128, 4097, 256)), "tau": 4096}
        with open(spec_path, "w", encoding="utf-8") as stream:
            json.dump(config, stream)
        result, seconds, rss = timed_audit(spec_path)
    print(json.dumps({"rows": result["rows"], "groups": len(result["groups"]),
                      "queries": len(result["times"]), "chi2": result["logrank"]["chi2"],
                      "seconds": round(seconds, 4), "rss_mib": round(rss, 2)}))


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "audit" and not sys.argv[2].startswith("-"):
        return audit(sys.argv[2])

    import argparse

    cli = argparse.ArgumentParser()
    commands = cli.add_subparsers(dest="command", required=True)
    gen = commands.add_parser("gen")
    gen.add_argument("path")
    gen.add_argument("--rows", type=int, required=True)
    gen.add_argument("--seed", type=int, default=73)
    gen.add_argument("--groups", type=int, default=4)
    audit_cli = commands.add_parser("audit")
    audit_cli.add_argument("path")
    bench_cli = commands.add_parser("bench")
    bench_cli.add_argument("--rows", type=int, default=400000)
    args = cli.parse_args()
    if args.command == "audit":
        return audit(args.path)
    if args.rows < 1 or (args.command == "gen" and not 1 <= args.groups <= 2**31):
        cli.error("rows and groups must be positive and groups must fit the record")
    if args.command == "gen":
        generate(args.path, args.rows, args.seed, args.groups)
    else:
        bench(args.rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
