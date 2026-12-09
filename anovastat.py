"""Weighted stratified variance decomposition and Welch ANOVA audit CLI & API."""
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

MAGIC = b"ANVST01\x00"
HEADER_FMT = "<8sQQ"
HEADER_SIZE = struct.calcsize(HEADER_FMT)
MAX_GROUPS = 4096


def _rss_bytes():
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


def generate(path, rows=500000, groups=16, seed=56, offset=0.0, scale=1.0, weight_scale=1.0):
    rng = random.Random(seed)
    buf = array("d")
    g_count = max(2, min(int(groups), MAX_GROUPS))
    for i in range(rows):
        g = i % g_count
        spread = 1.0 + 0.35 * (g % 5)
        y = offset + (10.0 + 2.5 * g + rng.gauss(0.0, spread)) * scale
        w = 0.0 if (i % 29 == 0) else (0.5 + (i % 9) * 0.25) * weight_scale
        buf.append(float(g))
        buf.append(y)
        buf.append(w)
    out = Path(path)
    with out.open("wb") as fh:
        fh.write(struct.pack(HEADER_FMT, MAGIC, rows, 0))
        buf.tofile(fh)
    return out


def audit(flat_rows, *, shard_rows=4096):
    if not isinstance(shard_rows, int) or isinstance(shard_rows, bool) or shard_rows <= 0:
        raise ValueError("invalid shard_rows")
    vals = list(flat_rows)
    if len(vals) == 0 or len(vals) % 3 != 0:
        raise ValueError("flat_rows length must be a positive multiple of 3")
    n = len(vals) // 3

    gw = {}
    gwy = {}
    gwy2 = {}
    gcnt = {}
    gseen = set()
    total_w = 0.0
    total_wy = 0.0
    total_wy2 = 0.0
    pos = 0

    for i in range(n):
        gd = vals[3 * i]
        y = vals[3 * i + 1]
        w = vals[3 * i + 2]
        if not (math.isfinite(gd) and math.isfinite(y) and math.isfinite(w)):
            raise ValueError("non-finite value")
        g = int(gd)
        if g != gd or g < 0 or g >= MAX_GROUPS or w < 0.0:
            raise ValueError("invalid record")
        gseen.add(g)
        if w == 0.0:
            continue
        pos += 1
        gw[g] = gw.get(g, 0.0) + w
        gwy[g] = gwy.get(g, 0.0) + w * y
        gwy2[g] = gwy2.get(g, 0.0) + w * y * y
        gcnt[g] = gcnt.get(g, 0) + 1
        total_w += w
        total_wy += w * y
        total_wy2 += w * y * y

    K = len(gseen)
    if K < 2 or total_w <= 0.0:
        raise ValueError("need at least 2 active groups")

    mu = total_wy / total_w
    var_total = total_wy2 / total_w - mu * mu
    var_between = 0.0
    var_within = 0.0
    mus = {}
    vgs = {}

    for g, wg in gw.items():
        mug = gwy[g] / wg
        vg = gwy2[g] / wg - mug * mug
        mus[g] = mug
        vgs[g] = vg
        var_between += (wg / total_w) * (mug - mu) ** 2
        var_within += (wg / total_w) * vg

    n_eff = total_w
    eta_sq = (var_between / var_total) if var_total > 0.0 else 0.0
    f_classic = None
    omega_sq = None
    if n_eff > K:
        msb = n_eff * var_between / (K - 1)
        msw = n_eff * var_within / (n_eff - K)
        if msw > 0.0:
            f_classic = msb / msw
            omega_sq = (n_eff * var_between - (K - 1) * msw) / (n_eff * var_total + msw)

    welch_f = None
    welch_df2 = None
    if all(gcnt[g] > 1 and vgs[g] > 0.0 for g in gw):
        a = {g: gcnt[g] / (vgs[g] * gcnt[g] / (gcnt[g] - 1)) for g in gw}
        A = sum(a.values())
        mu_w = sum(a[g] * mus[g] for g in gw) / A
        lam = (3.0 / (K * K - 1)) * sum(((1.0 - a[g] / A) ** 2) / (gcnt[g] - 1) for g in gw)
        welch_f = (sum(a[g] * (mus[g] - mu_w) ** 2 for g in gw) / (K - 1)) / (1.0 + (2.0 * (K - 2) / 3.0) * lam)
        welch_df2 = 1.0 / lam

    max_g = (max(mus.values()) - min(mus.values())) / math.sqrt(var_within) if var_within > 0.0 else None

    return {
        "ok": True,
        "n": n,
        "positive": pos,
        "active_groups": K,
        "n_eff": n_eff,
        "grand_mean": mu,
        "var_total": var_total,
        "var_between": var_between,
        "var_within": var_within,
        "eta_sq": eta_sq,
        "f_classic": f_classic,
        "omega_sq": omega_sq,
        "welch_f": welch_f,
        "welch_df2": welch_df2,
        "max_pairwise_g": max_g,
    }


def audit_file(path, *, shard_rows=4096):
    p = Path(path)
    raw = p.read_bytes()
    if len(raw) < HEADER_SIZE:
        raise ValueError("file too short")
    magic, n, reserved = struct.unpack(HEADER_FMT, raw[:HEADER_SIZE])
    if magic != MAGIC or n == 0 or reserved != 0:
        raise ValueError("invalid header")
    if len(raw) != HEADER_SIZE + n * 24:
        raise ValueError("unexpected file size")
    buf = array("d")
    buf.frombytes(raw[HEADER_SIZE:])
    return audit(buf, shard_rows=shard_rows)


def bench(rows=500000, groups=16, seed=56):
    tmp_dir = Path(".tmp")
    tmp_dir.mkdir(exist_ok=True)
    data_path = tmp_dir / "bench_anova.bin"
    generate(data_path, rows=rows, groups=groups, seed=seed)
    t0 = time.perf_counter()
    res = audit_file(data_path)
    elapsed = time.perf_counter() - t0
    res["seconds"] = elapsed
    res["rss_bytes"] = _rss_bytes()
    return res


def main(argv=None):
    parser = argparse.ArgumentParser(prog="anovastat.py")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("gen")
    p_gen.add_argument("path")
    p_gen.add_argument("--rows", type=int, default=500000)
    p_gen.add_argument("--groups", type=int, default=16)
    p_gen.add_argument("--seed", type=int, default=56)
    p_gen.add_argument("--offset", type=float, default=0.0)
    p_gen.add_argument("--scale", type=float, default=1.0)
    p_gen.add_argument("--weight-scale", type=float, default=1.0)

    p_aud = sub.add_parser("audit")
    p_aud.add_argument("path")
    p_aud.add_argument("--shard-rows", type=int, default=4096)

    p_bench = sub.add_parser("bench")
    p_bench.add_argument("--rows", type=int, default=500000)
    p_bench.add_argument("--groups", type=int, default=16)
    p_bench.add_argument("--seed", type=int, default=56)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "gen":
            generate(args.path, rows=args.rows, groups=args.groups, seed=args.seed,
                     offset=args.offset, scale=args.scale, weight_scale=args.weight_scale)
            print(json.dumps({"ok": True, "path": args.path, "rows": args.rows}))
        elif args.cmd == "audit":
            out = audit_file(args.path, shard_rows=args.shard_rows)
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
