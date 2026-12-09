"""Weighted PCA variance spectrum and reconstruction audit CLI & Python API."""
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

MAGIC = b"PCAST01\x00"
HEADER_FMT = "<8sQQ"
HEADER_SIZE = struct.calcsize(HEADER_FMT)
MAX_FEATURES = 16


def _rss_bytes():
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


def generate(path, rows=500000, features=8, seed=57, offset=0.0, scale=1.0, weight_scale=1.0):
    rng = random.Random(seed)
    p = max(1, min(int(features), MAX_FEATURES))
    out = Path(path)
    chunk = 4096
    with out.open("wb") as fh:
        fh.write(struct.pack(HEADER_FMT, MAGIC, rows, p))
        rem = rows
        i = 0
        while rem > 0:
            take = chunk if rem > chunk else rem
            buf = array("d")
            for _ in range(take):
                z1 = rng.gauss(0.0, 2.0)
                z2 = rng.gauss(0.0, 1.0)
                for j in range(p):
                    v = offset * (j + 1) + ((0.8 if j % 2 == 0 else -0.4) * z1 + (0.3 * (j % 3) - 0.2) * z2 + rng.gauss(0.0, 0.35 + 0.05 * j)) * scale
                    buf.append(v)
                w = 0.0 if (i % 31 == 0) else (0.5 + (i % 7) * 0.25) * weight_scale
                buf.append(w)
                i += 1
            buf.tofile(fh)
            rem -= take
    return out


def _jacobi_py(mat, p):
    a = [row[:] for row in mat]
    for _ in range(40):
        for i in range(p):
            for j in range(i + 1, p):
                aij = a[i][j]
                if abs(aij) < 1e-15:
                    continue
                tau = (a[j][j] - a[i][i]) / (2.0 * aij)
                t = (1.0 / (tau + math.hypot(1.0, tau))) if tau >= 0.0 else (-1.0 / (-tau + math.hypot(1.0, tau)))
                c = 1.0 / math.hypot(1.0, t)
                s = t * c
                a[i][i] -= t * aij
                a[j][j] += t * aij
                a[i][j] = a[j][i] = 0.0
                for r in range(p):
                    if r != i and r != j:
                        ari, arj = a[r][i], a[r][j]
                        a[r][i] = a[i][r] = c * ari - s * arj
                        a[r][j] = a[j][r] = s * ari + c * arj
    return sorted((a[i][i] for i in range(p)), reverse=True)


def audit(flat_rows, features, *, k=2, shard_rows=4096):
    if not isinstance(features, int) or isinstance(features, bool) or not (1 <= features <= MAX_FEATURES):
        raise ValueError("invalid features")
    if not isinstance(k, int) or isinstance(k, bool) or not (1 <= k <= features):
        raise ValueError("invalid k")
    if not isinstance(shard_rows, int) or isinstance(shard_rows, bool) or shard_rows <= 0:
        raise ValueError("invalid shard_rows")
    vals = list(flat_rows)
    stride = features + 1
    if len(vals) == 0 or len(vals) % stride != 0:
        raise ValueError("bad length")
    n = len(vals) // stride

    sx = [0.0] * features
    sxx = [[0.0] * features for _ in range(features)]
    W = 0.0
    pos = 0
    for i in range(n):
        base = i * stride
        w = vals[base + features]
        if not math.isfinite(w) or w < 0.0:
            raise ValueError("invalid weight")
        xs = vals[base:base + features]
        if not all(math.isfinite(x) for x in xs):
            raise ValueError("non-finite feature")
        if w > 0.0:
            pos += 1
        W += w
        for a in range(features):
            xa = xs[a]
            sx[a] += w * xa
            for b in range(features):
                sxx[a][b] += w * xa * xs[b]
    if pos == 0 or W <= 0.0:
        raise ValueError("no positive weights")

    means = [v / W for v in sx]
    cov = [[sxx[a][b] / W - means[a] * means[b] for b in range(features)] for a in range(features)]
    eigs = _jacobi_py(cov, features)
    tr = sum(eigs)
    ratios = [(e / tr) if tr > 0.0 else 0.0 for e in eigs]
    cum_k = sum(ratios[:k])
    recon = sum(eigs[k:])
    sum_sq = sum(e * e for e in eigs)
    eff_rank = (tr * tr / sum_sq) if sum_sq > 0.0 else 0.0
    ent = -sum(r * math.log(r) for r in ratios if r > 0.0)
    cond = (eigs[0] / eigs[-1]) if eigs[-1] > 0.0 else None

    return {
        "ok": True,
        "n": n,
        "features": features,
        "k": k,
        "positive": pos,
        "total_variance": tr,
        "eigenvalues": eigs,
        "explained_ratio": ratios,
        "cumulative_k": cum_k,
        "reconstruction_mse": recon,
        "effective_rank": eff_rank,
        "spectral_entropy": ent,
        "condition_number": cond,
    }


def audit_file(path, *, k=2, shard_rows=4096):
    p_path = Path(path)
    raw = p_path.read_bytes()
    if len(raw) < HEADER_SIZE:
        raise ValueError("file too short")
    magic, n, features = struct.unpack(HEADER_FMT, raw[:HEADER_SIZE])
    if magic != MAGIC or n == 0 or not (1 <= features <= MAX_FEATURES):
        raise ValueError("invalid header")
    if len(raw) != HEADER_SIZE + n * (features + 1) * 8:
        raise ValueError("unexpected file size")
    buf = array("d")
    buf.frombytes(raw[HEADER_SIZE:])
    return audit(buf, features, k=k, shard_rows=shard_rows)


def bench(rows=500000, features=8, k=3, seed=57):
    tmp_dir = Path(".tmp")
    tmp_dir.mkdir(exist_ok=True)
    data_path = tmp_dir / "bench_pca.bin"
    generate(data_path, rows=rows, features=features, seed=seed)
    t0 = time.perf_counter()
    res = audit_file(data_path, k=k)
    elapsed = time.perf_counter() - t0
    res["seconds"] = elapsed
    res["rss_bytes"] = _rss_bytes()
    return res


def main(argv=None):
    parser = argparse.ArgumentParser(prog="pcastat.py")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("gen")
    p_gen.add_argument("path")
    p_gen.add_argument("--rows", type=int, default=500000)
    p_gen.add_argument("--features", type=int, default=8)
    p_gen.add_argument("--seed", type=int, default=57)
    p_gen.add_argument("--offset", type=float, default=0.0)
    p_gen.add_argument("--scale", type=float, default=1.0)
    p_gen.add_argument("--weight-scale", type=float, default=1.0)

    p_aud = sub.add_parser("audit")
    p_aud.add_argument("path")
    p_aud.add_argument("--k", type=int, default=2)
    p_aud.add_argument("--shard-rows", type=int, default=4096)

    p_bench = sub.add_parser("bench")
    p_bench.add_argument("--rows", type=int, default=500000)
    p_bench.add_argument("--features", type=int, default=8)
    p_bench.add_argument("--k", type=int, default=3)
    p_bench.add_argument("--seed", type=int, default=57)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "gen":
            generate(args.path, rows=args.rows, features=args.features, seed=args.seed,
                     offset=args.offset, scale=args.scale, weight_scale=args.weight_scale)
            print(json.dumps({"ok": True, "path": args.path, "rows": args.rows}))
        elif args.cmd == "audit":
            out = audit_file(args.path, k=args.k, shard_rows=args.shard_rows)
            print(json.dumps(out, allow_nan=False))
        elif args.cmd == "bench":
            out = bench(rows=args.rows, features=args.features, k=args.k, seed=args.seed)
            print(json.dumps(out, allow_nan=False))
    except (ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
