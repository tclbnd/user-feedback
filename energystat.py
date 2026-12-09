"""CLI and binary access for weighted energy statistics."""
import argparse
from array import array
import ctypes as c
import json
import math
from pathlib import Path
import random
import resource
import struct
import sys
from tempfile import TemporaryDirectory
import time

MODES = {"grouped": 0, "paired": 1}
LIB = c.CDLL(str(Path(__file__).resolve().with_name("libenergy.so")))


class Result(c.Structure):
    _fields_ = [("n", c.c_size_t), ("positive", c.c_size_t), ("mode", c.c_size_t), ("metric", c.c_double * 3)]


def result(code, out):
    if code:
        raise ValueError("unable to read observations")
    fields = ("distance_correlation", "brownian_covariance_normalized") if out.mode else ("energy", "normalized_energy", "cvm")
    return dict(ok=True, n=out.n, positive=out.positive, mode="paired" if out.mode else "grouped",
                **{key: value if math.isfinite(value) else None for key, value in zip(fields, out.metric)})


def audit_file(path, *, shard_rows=4096):
    out = Result()
    return result(LIB.energy_file(bytes(Path(path).resolve()), c.c_size_t(shard_rows), c.byref(out)), out)


def audit(flat_rows, *, mode="grouped", shard_rows=4096):
    data = array("d", flat_rows)
    if not data or len(data) % 3:
        raise ValueError("expected triples")
    out = Result()
    view = (c.c_double * len(data)).from_buffer(data)
    return result(LIB.energy_rows(view, c.c_size_t(len(data)//3), c.c_size_t(MODES[mode]), c.byref(out)), out)


def generate(path, rows=500000, seed=110, mode="paired"):
    rng = random.Random(seed)
    with Path(path).open("wb") as output:
        output.write(struct.pack("<8sQQ", b"ENERG01\0", rows, MODES[mode]))
        data = array("d")
        for i in range(rows):
            x = rng.getrandbits(16) - 32768
            w = (i % 29) * 0.125
            y = (x * x >> 22) + rng.getrandbits(10)
            data.extend((x, y, w) if mode == "paired" else (x, w, float(i % 2)))
            if len(data) == 12288:
                data.tofile(output)
                data = array("d")
        data.tofile(output)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("gen", "audit", "bench"))
    parser.add_argument("path", nargs="?")
    parser.add_argument("--mode", choices=MODES, default="paired")
    parser.add_argument("--rows", type=int, default=500000)
    parser.add_argument("--seed", type=int, default=110)
    parser.add_argument("--shard-rows", type=int, default=4096)
    args = parser.parse_args()
    try:
        if args.command == "gen":
            generate(args.path, args.rows, args.seed, args.mode)
            output = {"ok": True, "rows": args.rows}
        elif args.command == "audit":
            output = audit_file(args.path, shard_rows=args.shard_rows)
        else:
            with TemporaryDirectory() as folder:
                path = Path(folder) / "observations.bin"
                generate(path, args.rows, args.seed, args.mode)
                start = time.perf_counter()
                output = audit_file(path, shard_rows=args.shard_rows)
                output["seconds"] = time.perf_counter() - start
                rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                output["rss_bytes"] = rss if sys.platform == "darwin" else rss * 1024
        print(json.dumps(output))
        return 0
    except (ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
