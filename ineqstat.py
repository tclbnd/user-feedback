"""Weighted stratified inequality and decomposable entropy audit CLI & Python API."""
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

MAGIC = b"INQST01\x00"
HEADER_FMT = "<8sQQ"
HEADER_SIZE = struct.calcsize(HEADER_FMT)
MAX_GROUPS = 4096


def _rss_bytes():
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


def generate(path, rows=500000, groups=16, seed=55, scale=1.0, weight_scale=1.0):
    rng = random.Random(seed)
    buf = array("d")
    g_count = max(1, min(int(groups), MAX_GROUPS))
    for i in range(rows):
        g = float(i % g_count)
        base = 5.0 + 3.5 * (i % g_count)
        y = (base + rng.expovariate(0.08)) * scale
        w = 0.0 if (i % 23 == 0) else (0.5 + (i % 11) * 0.25) * weight_scale
        buf.append(g)
        buf.append(y)
        buf.append(w)
    out = Path(path)
    with out.open("wb") as fh:
        fh.write(struct.pack(HEADER_FMT, MAGIC, rows, 0))
        buf.tofile(fh)
    return out


def _validate_epsilon(epsilon):
    if not isinstance(epsilon, (int, float)) or isinstance(epsilon, bool):
        raise ValueError("invalid epsilon")
    if not math.isfinite(epsilon) or epsilon <= 0.0 or epsilon > 10.0 or abs(epsilon - 1.0) < 1e-6:
        raise ValueError("epsilon out of range")
    return float(epsilon)


def audit(flat_rows, *, epsilon=0.5, shard_rows=4096):
    eps = _validate_epsilon(epsilon)
    if not isinstance(shard_rows, int) or isinstance(shard_rows, bool) or shard_rows <= 0:
        raise ValueError("invalid shard_rows")

    vals = list(flat_rows)
    if len(vals) == 0 or len(vals) % 3 != 0:
        raise ValueError("flat_rows length must be a positive multiple of 3")

    n = len(vals) // 3
    recs = []
    grp_w = {}
    grp_wy = {}
    grp_seen = set()
    total_w = 0.0
    total_wy = 0.0

    for i in range(n):
        g_raw = vals[3 * i]
        y = vals[3 * i + 1]
        w = vals[3 * i + 2]
        if not (math.isfinite(g_raw) and math.isfinite(y) and math.isfinite(w)):
            raise ValueError("non-finite value")
        g = int(g_raw)
        if g != g_raw or g < 0 or g >= MAX_GROUPS or y < 0.0 or w < 0.0:
            raise ValueError("invalid record value")
        grp_seen.add(g)
        if w == 0.0:
            continue
        recs.append((y, w, g))
        total_w += w
        total_wy += w * y
        grp_w[g] = grp_w.get(g, 0.0) + w
        grp_wy[g] = grp_wy.get(g, 0.0) + w * y

    if not recs or total_w <= 0.0 or total_wy <= 0.0:
        raise ValueError("no positive weighted mass")

    mu = total_wy / total_w
    recs.sort(key=lambda item: item[0])

    gini_num = 0.0
    cum_w = 0.0
    theil_t = 0.0
    theil_l = 0.0
    atk_sum = 0.0
    has_zero = False

    for y, w, g in recs:
        cum_w += w
        gini_num += w * y * (2.0 * cum_w - total_w)
        if y == 0.0:
            has_zero = True
        else:
            theil_t += (w * y / total_wy) * math.log(y / mu)
            theil_l += (w / total_w) * math.log(mu / y)
        atk_sum += (w / total_w) * (y ** (1.0 - eps))

    gini = gini_num / (total_w * total_wy)
    theil_tb = 0.0
    theil_tw = 0.0
    theil_lb = 0.0
    theil_lw = 0.0

    for g, wg in grp_w.items():
        wyg = grp_wy[g]
        if wg > 0.0 and wyg > 0.0:
            mug = wyg / wg
            theil_tb += (wg / total_w) * math.log(mug / mu)
            theil_lb += (wg / total_w) * math.log(mu / mug)

    for y, w, g in recs:
        mug = grp_wy[g] / grp_w[g]
        if y > 0.0 and mug > 0.0:
            theil_tw += (w / total_w) * math.log(y / mug)
            theil_lw += (w / total_w) * math.log(mug / y)

    atkinson = 1.0 - (atk_sum ** (1.0 / (1.0 - eps))) / mu

    lorenz = []
    m = len(recs)
    for d in range(1, 11):
        idx = int(m * d / 10)
        s = sum(w * y for y, w, _ in recs[:idx])
        lorenz.append(s / total_wy)

    return {
        "ok": True,
        "n": n,
        "positive": m,
        "active_groups": len(grp_seen),
        "mean": mu,
        "gini": gini,
        "theil_t": theil_t,
        "theil_t_between": theil_tb,
        "theil_t_within": theil_tw,
        "theil_l": None if has_zero else theil_l,
        "theil_l_between": None if has_zero else theil_lb,
        "theil_l_within": None if has_zero else theil_lw,
        "atkinson": atkinson,
        "lorenz_deciles": lorenz,
    }


def audit_file(path, *, epsilon=0.5, shard_rows=4096):
    p = Path(path)
    raw = p.read_bytes()
    if len(raw) < HEADER_SIZE:
        raise ValueError("file too short")
    magic, n, reserved = struct.unpack(HEADER_FMT, raw[:HEADER_SIZE])
    if magic != MAGIC or n == 0 or reserved != 0:
        raise ValueError("invalid header")
    expected = HEADER_SIZE + n * 24
    if len(raw) != expected:
        raise ValueError("unexpected file size")
    buf = array("d")
    buf.frombytes(raw[HEADER_SIZE:])
    return audit(buf, epsilon=epsilon, shard_rows=shard_rows)


def bench(rows=500000, groups=16, seed=55):
    tmp_dir = Path(".tmp")
    tmp_dir.mkdir(exist_ok=True)
    data_path = tmp_dir / "bench_ineq.bin"
    generate(data_path, rows=rows, groups=groups, seed=seed)
    t0 = time.perf_counter()
    res = audit_file(data_path, epsilon=0.5)
    elapsed = time.perf_counter() - t0
    res["seconds"] = elapsed
    res["rss_bytes"] = _rss_bytes()
    return res


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ineqstat.py")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("gen")
    p_gen.add_argument("path")
    p_gen.add_argument("--rows", type=int, default=500000)
    p_gen.add_argument("--groups", type=int, default=16)
    p_gen.add_argument("--seed", type=int, default=55)
    p_gen.add_argument("--scale", type=float, default=1.0)
    p_gen.add_argument("--weight-scale", type=float, default=1.0)

    p_aud = sub.add_parser("audit")
    p_aud.add_argument("path")
    p_aud.add_argument("--epsilon", type=float, default=0.5)
    p_aud.add_argument("--shard-rows", type=int, default=4096)

    p_bench = sub.add_parser("bench")
    p_bench.add_argument("--rows", type=int, default=500000)
    p_bench.add_argument("--groups", type=int, default=16)
    p_bench.add_argument("--seed", type=int, default=55)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "gen":
            generate(args.path, rows=args.rows, groups=args.groups, seed=args.seed,
                     scale=args.scale, weight_scale=args.weight_scale)
            print(json.dumps({"ok": True, "path": args.path, "rows": args.rows}))
        elif args.cmd == "audit":
            out = audit_file(args.path, epsilon=args.epsilon, shard_rows=args.shard_rows)
            print(json.dumps(out, allow_nan=False))
        elif args.cmd == "bench":
            out = bench(rows=args.rows, groups=args.groups, seed=args.seed)
            print(json.dumps(out, allow_nan=False))
    except (ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
