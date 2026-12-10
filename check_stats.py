"""Reference implementation + cross checks for the C weighted POT engine."""
import json
import math
import os
import random
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from evtstat import audit, audit_file, generate, MAGIC, HEADER  # noqa: E402

EPS = 4.0 * 2.220446049250313e-16
WORK = Path(__file__).resolve().parent
SCRATCH = WORK / "scratch"
SCRATCH.mkdir(exist_ok=True)


def reference(rows, f, T):
    """Pure-python implementation of the README specification."""
    pairs = [(rows[2 * i], rows[2 * i + 1]) for i in range(len(rows) // 2)]
    pos = [(x, w) for x, w in pairs if w > 0.0]
    W = sum(w for _, w in pos)

    def quantile(p):
        target = p * W
        ordered = sorted(pos, key=lambda t: -t[0])
        cum = 0.0
        k = 0
        while k < len(ordered):
            prev = cum
            cum += ordered[k][1]
            if cum >= target or (cum < target and (target - cum) <=
                                 EPS * max(abs(target), abs(cum))):
                break
            k += 1
        u = ordered[k][0]
        lo = k
        while lo > 0 and ordered[lo - 1][0] == u:
            lo -= 1
        hi = k + 1
        while hi < len(ordered) and ordered[hi][0] == u:
            hi += 1
        tie = sum(ordered[j][1] for j in range(lo, hi))
        below = sum(ordered[j][1] for j in range(lo))
        r = (target - below) / tie
        return u, ordered, k, lo, hi, r, target

    u, ordered, k, lo, hi, r, target = quantile(f)
    e = m1 = m2 = 0.0
    for j, (x, w) in enumerate(ordered[:hi]):
        incl = w if j < k else (w * r if lo <= j < hi else 0.0)
        if incl == 0.0:
            continue
        a = incl / target
        e += a * (x - u)
        z = math.log(x) - math.log(u)
        m1 += a * z
        m2 += a * z * z
    moment = None
    if m2 > 0.0 and (m2 - m1 * m1) > 0.0:
        denom = 1.0 - m1 * m1 / m2
        if denom > 0.0:
            moment = m1 + 1.0 - 0.5 / denom
    u4, *_ = quantile(f / 4.0)
    u2, *_ = quantile(f / 2.0)
    pickands = None
    if u4 - u2 > 0.0 and u2 - u > 0.0:
        pickands = math.log((u4 - u2) / (u2 - u)) / math.log(2.0)
    if e == 0.0:
        level = u
    elif moment is None or moment >= 1.0:
        level = None
    else:
        sigma = e * (1.0 - moment)
        level = u + sigma * math.log(T) if moment == 0.0 else \
            u + sigma * (math.pow(T, moment) - 1.0) / moment
    return dict(threshold=u, mean_excess=e, excess_ratio=e / u, hill=m1,
                moment=moment, pickands=pickands, return_level=level)


def close(a, b, rel=1e-12, abs_tol=1e-12):
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(a, b, rel_tol=rel, abs_tol=abs_tol)


def compare(name, rows, f=0.05, T=100.0):
    ref = reference(rows, f, T)
    got = audit(rows, tail_fraction=f, return_period=T, shard_rows=7)
    for key, val in ref.items():
        assert close(got[key], val), f"{name}: {key} got {got[key]} ref {val}"
    return got


def main():
    rng = random.Random(2024)

    # 1. hand-calculated weighted case with a fractional tie split
    # weights total 12, f=0.5 -> target 6. sorted desc: 10,8,6,4,2
    rows = [4, 3, 6, 1, 8, 4, 2, 2, 10, 2]
    out = compare("tie", rows, f=0.5, T=20.0)
    # cum weights: 2 (10), 6 (8) -> exact target, threshold 8
    assert out["threshold"] == 8.0
    # tail mass exactly target: a(10)=2/6, a(8)=4/6
    assert math.isclose(out["mean_excess"], (2.0 / 6.0) * 2.0)
    assert math.isclose(out["hill"], (2.0 / 6.0) * math.log(10.0 / 8.0))

    # fractional split: target falls inside tie group at value 6
    rows = [10, 2, 6, 8, 4, 2]  # W=12, f=0.5 target 6; 10(2), tie at 6 mass 8
    out = compare("fraction", rows, f=0.5, T=50.0)
    assert out["threshold"] == 6.0
    r = (6.0 - 2.0) / 8.0
    e = (2.0 / 6.0) * 4.0  # tie contributes zero excess
    assert math.isclose(out["mean_excess"], e)
    assert out["pickands"] is None  # quantiles collapse on ties

    # 2. constant positive sample -> degenerate statistics
    const = [7.0, 1.0] * 8
    out = audit(const, tail_fraction=0.25)
    assert out["threshold"] == 7.0 and out["mean_excess"] == 0.0
    assert out["excess_ratio"] == 0.0 and out["hill"] == 0.0
    assert out["moment"] is None and out["pickands"] is None
    assert out["return_level"] == 7.0

    # 3. zero-weight huge observations must not move anything
    base = [1.0, 1.0, 2.0, 1.0, 3.0, 1.0, 4.0, 1.0]
    with_zero = [1e9, 0.0, 1.0, 1.0, 2.0, 1.0, 3.0, 1.0, 4.0, 1.0]
    a = audit(base, tail_fraction=0.5)
    b = audit(with_zero, tail_fraction=0.5)
    assert b["n"] == 5 and b["positive"] == 4
    for key in ("threshold", "mean_excess", "hill", "moment", "pickands",
                "return_level"):
        assert close(a[key], b[key]), key

    # 4. random cross-checks against reference, with permutations & shards
    for trial in range(60):
        m = rng.randint(2, 120)
        vals = [rng.choice([1.0, 2.0, 4.0, 8.0, 16.0]) if rng.random() < 0.3
                else rng.uniform(0.1, 50.0) for _ in range(m)]
        weights = [0.0 if rng.random() < 0.15 else rng.uniform(0.05, 5.0)
                   for _ in range(m)]
        rows = [v for pair in zip(vals, weights) for v in pair]
        f = rng.uniform(0.02, 0.9)
        T = rng.uniform(1.5, 500.0)
        ref = reference(rows, f, T)
        order = list(range(m))
        rng.shuffle(order)
        shuffled = [v for i in order for v in (vals[i], weights[i])]
        for shard in (1, 2, 3, 17, 4096):
            try:
                got = audit(rows, tail_fraction=f, return_period=T,
                            shard_rows=shard)
                got_s = audit(shuffled, tail_fraction=f, return_period=T,
                              shard_rows=shard)
            except ValueError:
                import pprint
                pprint.pp({"trial": trial, "shard": shard, "f": f, "T": T,
                           "m": m, "vals": vals, "weights": weights,
                           "ref": ref})
                raise
            for key, val in ref.items():
                assert close(got[key], val), f"trial{trial} {key} {got[key]} vs {val}"
                assert close(got_s[key], val), f"shuffle trial{trial} {key}"
            assert got["n"] == m and got["positive"] == sum(w > 0 for w in weights)

    # 5. invariance: uniform weight scaling and observation scaling
    for trial in range(20):
        m = 40
        vals = [rng.uniform(0.5, 100.0) for _ in range(m)]
        weights = [rng.uniform(0.1, 4.0) for _ in range(m)]
        rows = [v for pair in zip(vals, weights) for v in pair]
        for cw in (0.001, 37.0, 1e6, 1e-9):
            scaled_w = [v for pair in zip(vals, [w * cw for w in weights])
                        for v in pair]
            g0 = audit(rows, tail_fraction=0.1)
            g1 = audit(scaled_w, tail_fraction=0.1)
            for key in ("threshold", "mean_excess", "excess_ratio", "hill",
                        "moment", "pickands", "return_level"):
                assert close(g0[key], g1[key], rel=1e-11), f"wscale {key}"
        for cx in (0.01, 12.5, 1e4):
            scaled_x = [v for pair in zip([x * cx for x in vals], weights)
                        for v in pair]
            g0 = audit(rows, tail_fraction=0.1, return_period=80.0)
            g1 = audit(scaled_x, tail_fraction=0.1, return_period=80.0)
            for key in ("threshold", "mean_excess", "return_level"):
                assert math.isclose(g0[key] * cx, g1[key], rel_tol=1e-11), key
            for key in ("excess_ratio", "hill", "moment", "pickands"):
                assert close(g0[key], g1[key], rel=1e-11), f"xscale {key}"

    # 6. extreme magnitudes stay finite and keep proportionality
    huge = [1e150, 1.0, 2e150, 1.0, 4e150, 1.0, 8e150, 1.0]
    tiny = [1e-150, 1.0, 2e-150, 1.0, 4e-150, 1.0, 8e-150, 1.0]
    gh = audit(huge, tail_fraction=0.75)
    gt = audit(tiny, tail_fraction=0.75)
    assert math.isclose(gh["threshold"] / gt["threshold"], 1e300, rel_tol=1e-12)
    assert math.isclose(gh["mean_excess"] / gt["mean_excess"], 1e300, rel_tol=1e-12)
    assert math.isclose(gh["return_level"] / gt["return_level"], 1e300, rel_tol=1e-12)
    assert close(gh["hill"], gt["hill"])
    giant_w = [5.0, 1e200, 8.0, 1e200, 12.0, 1e200]
    normal_w = [5.0, 1.0, 8.0, 1.0, 12.0, 1.0]
    assert audit(giant_w, tail_fraction=0.5)["threshold"] == \
        audit(normal_w, tail_fraction=0.5)["threshold"]

    # 7. invalid observations and parameters are rejected
    bad_rows = [
        [float("nan"), 1.0, 2.0, 1.0],
        [float("inf"), 1.0, 2.0, 1.0],
        [-1.0, 1.0, 2.0, 1.0],
        [0.0, 1.0, 2.0, 1.0],
        [1.0, float("nan"), 2.0, 1.0],
        [1.0, -0.1, 2.0, 1.0],
        [1.0, 0.0, 2.0, 0.0],  # all-zero weights
    ]
    for bad in bad_rows:
        try:
            audit(bad)
            raise AssertionError("should reject " + repr(bad))
        except ValueError:
            pass
    for kwargs in (dict(tail_fraction=0.0), dict(tail_fraction=1.0),
                   dict(tail_fraction=float("inf")),
                   dict(return_period=1.0), dict(return_period=0.5),
                   dict(shard_rows=0), dict(shard_rows=-3)):
        try:
            audit([1.0, 1.0, 2.0, 1.0], **kwargs)
            raise AssertionError("should reject " + repr(kwargs))
        except ValueError:
            pass
    for kwargs in (dict(tail_fraction=True), dict(return_period=False),
                   dict(shard_rows=4096.0), dict(shard_rows=True)):
        try:
            audit([1.0, 1.0, 2.0, 1.0], **kwargs)
            raise AssertionError("bool/float should reject " + repr(kwargs))
        except ValueError:
            pass
    try:
        audit([1.0, 1.0, 2.0])  # odd length
        raise AssertionError("odd length")
    except ValueError:
        pass

    # 8. file-level checks: truncation, trailing bytes, bad magic, reserved
    good = SCRATCH / "good.bin"
    generate(good, 128, 114)
    out_file = audit_file(good)
    out_mem = audit([v for t in _read(good) for v in t]) if False else None
    raw = good.read_bytes()
    for corrupt, label in [
        (raw[:-8], "truncated"),
        (raw + b"\x00" * 16, "trailing"),
        (b"XXXX001\x00" + raw[8:], "magic"),
        (raw[:16] + struct.pack("<Q", 1) + raw[24:], "reserved"),
    ]:
        p = SCRATCH / ("bad_%s.bin" % label)
        p.write_bytes(corrupt)
        try:
            audit_file(p)
            raise AssertionError("file should fail: " + label)
        except ValueError:
            pass
    assert out_file["n"] == 128

    # 9. full 500k benchmark: time and RSS budgets
    big = SCRATCH / "peaks500k.bin"
    generate(big, 500000, 114)
    start = time.perf_counter()
    bout = audit_file(big)
    elapsed = time.perf_counter() - start
    rss_kb = __import__("resource").getrusage(__import__("resource").RUSAGE_SELF).ru_maxrss
    rss_bytes = rss_kb  # darwin reports bytes
    print(json.dumps({"seconds": elapsed, "rss_bytes": rss_bytes,
                      "threshold": bout["threshold"], "positive": bout["positive"]},
                     indent=2))
    assert elapsed < 0.16, f"too slow: {elapsed}"
    assert rss_bytes < 48 * 1024 * 1024, f"too much memory: {rss_bytes}"

    # 10. CLI error envelope
    import subprocess
    proc = subprocess.run(
        [sys.executable, "-B", str(WORK / "evtstat.py"), "audit",
         str(SCRATCH / "bad_magic.bin")],
        capture_output=True, text=True)
    payload = json.loads(proc.stdout)
    assert proc.returncode == 1 and payload["ok"] is False and payload["error"]

    print("ALL CHECKS PASSED")


def _read(path):
    with open(path, "rb") as fh:
        magic, n, _ = HEADER.unpack(fh.read(HEADER.size))
        assert magic == MAGIC
        data = fh.read()
    return [struct.unpack("<dd", data[i:i + 16]) for i in range(0, len(data), 16)]


if __name__ == "__main__":
    main()
