"""Baseline pure-Python weighted discrete information statistics."""
import array
import json
import math
import sys
import time


def analyze(a, b, w, n_bins=32):
    n = len(a)
    if n == 0 or n != len(b) or n != len(w):
        raise ValueError("invalid lengths")
    pa = [0.0] * n_bins
    pb = [0.0] * n_bins
    pab = {}
    sw = 0.0
    sw2 = 0.0
    for i in range(n):
        ai = int(a[i])
        bi = int(b[i])
        wi = float(w[i])
        pa[ai] += wi
        pb[bi] += wi
        pab[(ai, bi)] = pab.get((ai, bi), 0.0) + wi
        sw += wi
        sw2 += wi * wi
    if sw <= 0.0:
        raise ValueError("zero total weight")

    h_a = -sum((v / sw) * math.log(v / sw) for v in pa if v > 0.0)
    h_b = -sum((v / sw) * math.log(v / sw) for v in pb if v > 0.0)
    h_ab = -sum((v / sw) * math.log(v / sw) for v in pab.values() if v > 0.0)
    mi = h_a + h_b - h_ab
    nmi = (2.0 * mi) / (h_a + h_b)

    jsd = 0.0
    for k in range(n_bins):
        pk = pa[k] / sw
        qk = pb[k] / sw
        mk = 0.5 * (pk + qk)
        if mk > 0.0:
            jsd += 0.5 * pk * math.log(pk / mk) + 0.5 * qk * math.log(qk / mk)

    gini_a = 1.0 - sum((v / sw) ** 2 for v in pa)
    n_eff = (sw * sw) / sw2
    return {
        "h_a": h_a,
        "h_b": h_b,
        "h_ab": h_ab,
        "mi": mi,
        "nmi": nmi,
        "jsd": jsd,
        "gini_a": gini_a,
        "n_eff": n_eff,
        "n_pos": n,
    }


def run_bench():
    n = 500000
    a = array.array("i", ((i * 13 + 7) % 32 for i in range(n)))
    b = array.array("i", ((i * 17 + (i % 5)) % 32 for i in range(n)))
    w = array.array("d", (1.0 + (i % 9) * 0.25 for i in range(n)))
    t0 = time.perf_counter()
    r = analyze(a, b, w, n_bins=32)
    dt = time.perf_counter() - t0
    print(json.dumps({"ok": True, "n": n, "seconds": round(dt, 4), "mi": round(r["mi"], 6), "n_eff": round(r["n_eff"], 2)}))


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "bench":
        run_bench()
    else:
        sys.exit("usage: python3 histstat.py bench")
