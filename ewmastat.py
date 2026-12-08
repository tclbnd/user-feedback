"""Baseline pure-Python naive exponentially weighted moments."""
import array
import json
import math
import sys
import time


def ewm_summary(ts, xs, ys, half_life=10.0):
    n = len(ts)
    if n == 0 or n != len(xs) or n != len(ys):
        raise ValueError("invalid lengths")
    # Naive formula: E[x^2] - E[x]^2 with fixed decay ignoring actual non-uniform dt gaps
    t_end = float(ts[-1])
    sw = 0.0
    sw2 = 0.0
    sx = 0.0
    sy = 0.0
    sxx = 0.0
    syy = 0.0
    sxy = 0.0
    for i in range(n):
        dt = t_end - float(ts[i])
        w = 2.0 ** (-dt / float(half_life))
        x = float(xs[i])
        y = float(ys[i])
        sw += w
        sw2 += w * w
        sx += w * x
        sy += w * y
        sxx += w * x * x
        syy += w * y * y
        sxy += w * x * y
    mx = sx / sw
    my = sy / sw
    denom = sw - (sw2 / sw)
    vx = (sxx - sw * mx * mx) / denom if denom > 0.0 else 0.0
    vy = (syy - sw * my * my) / denom if denom > 0.0 else 0.0
    cxy = (sxy - sw * mx * my) / denom if denom > 0.0 else 0.0
    corr = cxy / math.sqrt(vx * vy) if (vx > 0.0 and vy > 0.0) else 0.0
    return {
        "mean_x": mx,
        "mean_y": my,
        "var_x": vx,
        "var_y": vy,
        "cov_xy": cxy,
        "corr_xy": corr,
        "n_eff": (sw * sw) / sw2,
    }


def run_bench():
    n = 500000
    ts = array.array("d", (i * 0.25 + (i % 5) * 0.01 for i in range(n)))
    xs = array.array("d", (1e9 + ((i * 37) % 1000) * 0.01 for i in range(n)))
    ys = array.array("d", (1e9 + ((i * 53) % 1000) * 0.02 for i in range(n)))
    t0 = time.perf_counter()
    r = ewm_summary(ts, xs, ys, half_life=50.0)
    dt = time.perf_counter() - t0
    print(json.dumps({"ok": True, "n": n, "seconds": round(dt, 4), "var_x": round(r["var_x"], 6), "n_eff": round(r["n_eff"], 2)}))


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "bench":
        run_bench()
    else:
        sys.exit("usage: python3 ewmastat.py bench")
