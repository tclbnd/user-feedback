"""Baseline pure-Python weighted robust location & scale estimator."""
import array
import json
import math
import sys
import time


def _weighted_quantile_naive(pairs, q, total_w):
    if q <= 0.0:
        return pairs[0][0]
    if q >= 1.0:
        return pairs[-1][0]
    target = q * total_w
    acc = 0.0
    prev_x, prev_c = pairs[0][0], 0.0
    for idx, (x, w) in enumerate(pairs):
        c = acc + 0.5 * w
        if idx == 0 and target <= c:
            return x
        if idx > 0 and target <= c:
            frac = (target - prev_c) / (c - prev_c) if c > prev_c else 0.0
            return prev_x + frac * (x - prev_x)
        prev_x, prev_c = x, c
        acc += w
    return pairs[-1][0]


def summarize(xs, ws, qs=(0.1, 0.25, 0.5, 0.75, 0.9), alpha=0.1, huber_k=1.345):
    n = len(xs)
    if n == 0 or n != len(ws):
        raise ValueError("invalid lengths")
    pairs = sorted((float(xs[i]), float(ws[i])) for i in range(n))
    total_w = sum(w for _, w in pairs)
    if total_w <= 0.0:
        raise ValueError("non-positive total weight")

    q_vals = [_weighted_quantile_naive(pairs, float(q), total_w) for q in qs]
    med = _weighted_quantile_naive(pairs, 0.5, total_w)

    devs = sorted((abs(x - med), w) for x, w in pairs)
    mad = 1.4826 * _weighted_quantile_naive(devs, 0.5, total_w)

    lo = alpha * total_w
    hi = (1.0 - alpha) * total_w
    acc = 0.0
    t_num = 0.0
    t_den = 0.0
    for x, w in pairs:
        if acc + w > lo and acc < hi:
            t_num += x * w
            t_den += w
        acc += w
    trimmed = t_num / t_den if t_den > 0.0 else med

    mu = med
    for _ in range(30):
        num = 0.0
        den = 0.0
        for x, w in pairs:
            r = abs(x - mu) / mad
            psi_w = 1.0 if r <= huber_k else (huber_k / r)
            num += w * psi_w * x
            den += w * psi_w
        new_mu = num / den
        if abs(new_mu - mu) < 1e-12:
            mu = new_mu
            break
        mu = new_mu

    return {
        "quantiles": q_vals,
        "median": med,
        "mad": mad,
        "trimmed_mean": trimmed,
        "huber_loc": mu,
        "n_effective": len(pairs),
    }


def run_bench():
    n = 500000
    xs = array.array("d", ((i * 2654435761 % 1000003) / 1000.0 - 500.0 for i in range(n)))
    ws = array.array("d", (1.0 + (i % 7) * 0.5 for i in range(n)))
    t0 = time.perf_counter()
    res = summarize(xs, ws)
    dt = time.perf_counter() - t0
    print(json.dumps({"ok": True, "n": n, "seconds": round(dt, 4), "median": round(res["median"], 6), "mad": round(res["mad"], 6)}))


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "bench":
        run_bench()
    else:
        sys.exit("usage: python3 quantstat.py bench")
