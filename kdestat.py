"""Weighted 1D Gaussian KDE, adaptive bandwidth, and differential entropy CLI & API."""
import argparse
from array import array
import json
import math
from pathlib import Path
import random
import resource
import struct
import sys
import time

MAGIC = b"KDEST01\x00"
HEADER_FMT = "<8sQQ"
HEADER_SIZE = struct.calcsize(HEADER_FMT)
MIN_GRID = 8
MAX_GRID = 256


def _rss_bytes():
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


def generate(path, rows=500000, seed=58, offset=0.0, scale=1.0, weight_scale=1.0):
    rng = random.Random(seed)
    buf = array("d")
    for i in range(rows):
        x = (rng.gauss(-1.5, 0.8) if (i % 3 != 0) else rng.gauss(2.2, 1.1)) * scale + offset
        w = 0.0 if (i % 29 == 0) else (0.5 + (i % 7) * 0.25) * weight_scale
        buf.append(x)
        buf.append(w)
    out = Path(path)
    with out.open("wb") as fh:
        fh.write(struct.pack(HEADER_FMT, MAGIC, rows, 0))
        buf.tofile(fh)
    return out


def audit(flat_rows, *, grid_size=64, bw_scale=1.0, shard_rows=4096):
    if not isinstance(grid_size, int) or isinstance(grid_size, bool) or not (MIN_GRID <= grid_size <= MAX_GRID):
        raise ValueError("invalid grid_size")
    if not isinstance(bw_scale, (int, float)) or isinstance(bw_scale, bool) or not math.isfinite(bw_scale) or not (0.1 <= bw_scale <= 10.0):
        raise ValueError("invalid bw_scale")
    if not isinstance(shard_rows, int) or isinstance(shard_rows, bool) or shard_rows <= 0:
        raise ValueError("invalid shard_rows")
    vals = list(flat_rows)
    if len(vals) == 0 or len(vals) % 2 != 0:
        raise ValueError("length must be positive even")
    n = len(vals) // 2

    xs = []
    ws = []
    W = 0.0
    sx = 0.0
    sx2 = 0.0
    for i in range(n):
        x = vals[2 * i]
        w = vals[2 * i + 1]
        if not (math.isfinite(x) and math.isfinite(w)) or w < 0.0:
            raise ValueError("invalid value or weight")
        if w > 0.0:
            xs.append(x)
            ws.append(w)
            W += w
            sx += w * x
            sx2 += w * x * x
    if not xs or W <= 0.0:
        raise ValueError("no positive weights")

    mu = sx / W
    var = sx2 / W - mu * mu
    sigma = math.sqrt(var)
    sxs = sorted(xs)
    q25 = sxs[len(sxs) // 4]
    q75 = sxs[(3 * len(sxs)) // 4]
    iqr = q75 - q25
    s_rob = min(sigma, iqr / 1.349) if iqr > 0.0 else sigma
    h = bw_scale * 0.9 * s_rob * (W ** -0.2)

    a = mu - 4.0 * sigma
    delta = (8.0 * sigma) / (grid_size - 1)
    norm = 1.0 / (W * h * math.sqrt(2.0 * math.pi))
    dens = []
    for j in range(grid_size):
        tj = a + j * delta
        acc = 0.0
        for x, w in zip(xs, ws):
            z = (tj - x) / h
            acc += w * math.exp(-0.5 * z * z)
        dens.append(acc * norm)

    mass = 0.0
    rough = 0.0
    ent = 0.0
    best_j = 0
    max_d = -1.0
    for j, f in enumerate(dens):
        c = 0.5 if (j == 0 or j == grid_size - 1) else 1.0
        mass += c * delta * f
        rough += c * delta * f * f
        if f > 0.0:
            ent -= c * delta * f * math.log(f)
        if f > max_d:
            max_d = f
            best_j = j

    return {
        "ok": True,
        "n": n,
        "positive": len(xs),
        "n_eff": W,
        "mean": mu,
        "std": sigma,
        "iqr": iqr,
        "bandwidth": h,
        "grid_mass": mass,
        "roughness": sigma * rough,
        "differential_entropy": ent,
        "renyi2_entropy": -math.log(rough),
        "mode_z": ((a + best_j * delta) - mu) / sigma,
        "peak_scaled_density": sigma * max_d,
    }


def audit_file(path, *, grid_size=64, bw_scale=1.0, shard_rows=4096):
    p = Path(path)
    raw = p.read_bytes()
    if len(raw) < HEADER_SIZE:
        raise ValueError("file too short")
    magic, n, reserved = struct.unpack(HEADER_FMT, raw[:HEADER_SIZE])
    if magic != MAGIC or n == 0 or reserved != 0:
        raise ValueError("invalid header")
    if len(raw) != HEADER_SIZE + n * 16:
        raise ValueError("unexpected file size")
    buf = array("d")
    buf.frombytes(raw[HEADER_SIZE:])
    return audit(buf, grid_size=grid_size, bw_scale=bw_scale, shard_rows=shard_rows)


def bench(rows=500000, grid_size=64, seed=58):
    tmp_dir = Path(".tmp")
    tmp_dir.mkdir(exist_ok=True)
    data_path = tmp_dir / "bench_kde.bin"
    generate(data_path, rows=rows, seed=seed)
    t0 = time.perf_counter()
    res = audit_file(data_path, grid_size=grid_size)
    elapsed = time.perf_counter() - t0
    res["seconds"] = elapsed
    res["rss_bytes"] = _rss_bytes()
    return res


def main(argv=None):
    parser = argparse.ArgumentParser(prog="kdestat.py")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("gen")
    p_gen.add_argument("path")
    p_gen.add_argument("--rows", type=int, default=500000)
    p_gen.add_argument("--seed", type=int, default=58)
    p_gen.add_argument("--offset", type=float, default=0.0)
    p_gen.add_argument("--scale", type=float, default=1.0)
    p_gen.add_argument("--weight-scale", type=float, default=1.0)

    p_aud = sub.add_parser("audit")
    p_aud.add_argument("path")
    p_aud.add_argument("--grid-size", type=int, default=64)
    p_aud.add_argument("--bw-scale", type=float, default=1.0)
    p_aud.add_argument("--shard-rows", type=int, default=4096)

    p_bench = sub.add_parser("bench")
    p_bench.add_argument("--rows", type=int, default=500000)
    p_bench.add_argument("--grid-size", type=int, default=64)
    p_bench.add_argument("--seed", type=int, default=58)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "gen":
            generate(args.path, rows=args.rows, seed=args.seed,
                     offset=args.offset, scale=args.scale, weight_scale=args.weight_scale)
            print(json.dumps({"ok": True, "path": args.path, "rows": args.rows}))
        elif args.cmd == "audit":
            out = audit_file(args.path, grid_size=args.grid_size,
                             bw_scale=args.bw_scale, shard_rows=args.shard_rows)
            print(json.dumps(out, allow_nan=False))
        elif args.cmd == "bench":
            out = bench(rows=args.rows, grid_size=args.grid_size, seed=args.seed)
            print(json.dumps(out, allow_nan=False))
    except (ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
