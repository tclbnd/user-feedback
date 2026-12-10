import json, subprocess, tempfile, random, os, math
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "tdigest"

def run_ops(lines):
    tmp = ROOT / "tmp"
    tmp.mkdir(exist_ok=True)
    p = tmp / "ops.txt"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=15)
    assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
    return [json.loads(l) for l in r.stdout.strip().splitlines() if l.strip()]

def test_basic_uniform():
    lines = ["NEW d 100"] + [f"ADD d {i}" for i in range(1, 201)] + ["QUANTILE d 0.5", "QUANTILE d 0.0", "QUANTILE d 1.0", "STATS d"]
    out = run_ops(lines)
    assert abs(out[0]["value"] - 100.5) <= 2.5, out[0]
    assert abs(out[1]["value"] - 1.0) <= 1e-9, out[1]
    assert abs(out[2]["value"] - 200.0) <= 1e-9, out[2]

def test_weight_scale_invariance():
    random.seed(1)
    samples = [(10 ** random.uniform(-6, 6), 10 ** random.uniform(-60, 60)) for _ in range(5000)]

    def queries(c):
        lines = ["NEW a 100"]
        for x, w in samples:
            lines.append(f"ADD a {x * 1.0:.17g} {w * c:.17g}")
        for q in [0, 1e-4, 1e-3, 0.01, 0.1, 0.5, 0.9, 0.99, 0.999, 0.9999, 1]:
            lines.append(f"QUANTILE a {q:.17g}")
        for x in [1e-6, 1e-3, 1.0, 1e3, 1e6]:
            lines.append(f"CDF a {x:.17g}")
        lines.append("STATS a")
        return run_ops(lines)

    base = queries(1.0)
    for c in [1e-120, 1e-50, 1e-3, 3.0, 1e50, 1e120]:
        alt = queries(c)
        for b, a in zip(base, alt):
            if b["op"] == "stats":
                assert b["count"] == a["count"], (c, b, a)
                assert b["centroids"] == a["centroids"], (c, b, a)
                for key in ("min", "max"):
                    assert abs(b[key] - a[key]) <= 1e-12 * max(1.0, abs(b[key])), (c, key, b, a)
                continue
            bv = b["value"] if b["value"] is not None else 0.0
            av = a["value"] if a["value"] is not None else 0.0
            assert abs(bv - av) <= 1e-9 * max(1.0, abs(bv)), (c, b, a)

def test_merge_order_stability():
    random.seed(2)
    data = []
    for _ in range(80000):
        x = 10 ** random.uniform(-4, 6)
        w = 10 ** random.uniform(-2, 2)
        data.append((x, w))

    ordered = sorted(data)
    total_w = sum(w for _, w in ordered)
    cum = []
    s = 0.0
    for _, w in ordered:
        s += w
        cum.append(s)

    def true_rank(v):
        import bisect
        xs = [p[0] for p in ordered]
        i = bisect.bisect_right(xs, v)
        lo = cum[i - 1] if i > 0 else 0.0
        hi = cum[i] if i < len(cum) else total_w
        return 0.5 * (lo + hi) / total_w

    def merge_order(order):
        lines = ["NEW s0 200", "NEW s1 200", "NEW s2 200", "NEW s3 200"]
        for si in range(4):
            for x, w in data[si * 20000:(si + 1) * 20000]:
                lines.append(f"ADD s{si} {x:.17g} {w:.17g}")
        lines.append(f"MERGE s{order[0]} s{order[1]}")
        lines.append(f"MERGE s{order[2]} s{order[3]}")
        lines.append("MERGE s0 s2")
        qs = [1e-4, 1e-3, 0.01, 0.1, 0.5, 0.9, 0.99, 0.999, 0.9999]
        for q in qs:
            lines.append(f"QUANTILE s0 {q:.17g}")
        out = run_ops(lines)
        return qs, [r["value"] for r in out]

    for order in ([0, 1, 2, 3], [0, 2, 1, 3], [0, 3, 1, 2], [1, 0, 3, 2]):
        qs, vals = merge_order(order)
        for q, v in zip(qs, vals):
            err = abs(true_rank(v) - q)
            assert err <= 0.02, (order, q, v, err)

def test_bounds_and_monotonicity():
    random.seed(3)
    xs = [10 ** random.uniform(-8, 8) for _ in range(50000)]
    lines = ["NEW m 200"] + [f"ADD m {x:.17g}" for x in xs]
    qs = [i / 2000 for i in range(2001)]
    lines += [f"QUANTILE m {q:.17g}" for q in qs]
    lines.append("STATS m")
    st = run_ops(lines)
    vals = [r["value"] for r in st[:-1]]
    stats = st[-1]
    for i in range(1, len(vals)):
        assert vals[i] >= vals[i - 1]
    for v in vals:
        assert stats["min"] <= v <= stats["max"]
    assert abs(vals[0] - stats["min"]) <= 1e-9 * max(1.0, abs(stats["min"]))
    assert abs(vals[-1] - stats["max"]) <= 1e-9 * max(1.0, abs(stats["max"]))
    assert stats["centroids"] <= 204

if __name__ == "__main__":
    test_basic_uniform()
    test_weight_scale_invariance()
    test_merge_order_stability()
    test_bounds_and_monotonicity()
    print("test_basic OK")
