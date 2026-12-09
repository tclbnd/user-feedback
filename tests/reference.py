"""Pure-Python reference implementation of the README definitions.

It mirrors src/tail.c independently (plain cumulative proportions, no
compensated summation) so the tests can cross-check the native library
against the specification rather than against itself.
"""
import math


def _tiers(values, weights):
    merged = {}
    for x, w in zip(values, weights):
        if w > 0:
            merged[x] = merged.get(x, 0.0) + w
    items = sorted(merged.items())
    xs = [x for x, _ in items]
    ws = [w for _, w in items]
    total = sum(ws)
    cum = []
    running = 0.0
    for w in ws:
        running += w
        cum.append(running / total)
    return xs, ws, cum


def _quantile(xs, cum, p):
    k = len(xs)
    first_mid = cum[0] / 2.0
    if p <= first_mid:
        return xs[0]
    for j in range(1, k):
        midpoint = (cum[j - 1] + cum[j]) / 2.0
        if p <= midpoint:
            previous = first_mid if j == 1 else (cum[j - 2] + cum[j - 1]) / 2.0
            fraction = (p - previous) / (midpoint - previous)
            return xs[j - 1] + fraction * (xs[j] - xs[j - 1])
    return xs[-1]


def _step_integral(xs, cum, lo, hi):
    if hi <= lo:
        return 0.0
    total = 0.0
    lower = lo
    for j, x in enumerate(xs):
        start = 0.0 if j == 0 else cum[j - 1]
        end = cum[j]
        if end <= lower:
            continue
        upper = min(end, hi)
        if upper > lower:
            total += x * (upper - max(lower, start))
        lower = end
    return total


def reference(flat, alpha=0.1):
    if len(flat) % 2:
        raise ValueError("expected value/weight pairs")
    values = flat[0::2]
    weights = flat[1::2]
    for x, w in zip(values, weights):
        if not math.isfinite(x) or not math.isfinite(w) or w < 0:
            raise ValueError("invalid observations")
    if not any(w > 0 for w in weights):
        raise ValueError("no positive weight")
    xs, ws, cum = _tiers(values, weights)
    total = sum(ws)
    q_low = _quantile(xs, cum, alpha)
    median = _quantile(xs, cum, 0.5)
    q_high = _quantile(xs, cum, 1 - alpha)
    lower_cvar = _step_integral(xs, cum, 0.0, alpha) / alpha
    upper_cvar = _step_integral(xs, cum, 1 - alpha, 1.0) / alpha
    trimmed_mean = _step_integral(xs, cum, alpha, 1 - alpha) / (1 - 2 * alpha)
    winsorized = [min(max(x, q_low), q_high) for x in xs]
    mu = sum(w * y for w, y in zip(ws, winsorized)) / total
    m2 = sum(w * (y - mu) ** 2 for w, y in zip(ws, winsorized)) / total
    m3 = sum(w * (y - mu) ** 3 for w, y in zip(ws, winsorized)) / total
    m4 = sum(w * (y - mu) ** 4 for w, y in zip(ws, winsorized)) / total
    std = math.sqrt(max(0.0, m2))
    if m2 > 0:
        skew = m3 / (m2 * std)
        excess = m4 / (m2 * m2) - 3.0
    else:
        skew = excess = None
    return {
        "q_low": q_low,
        "median": median,
        "q_high": q_high,
        "trimmed_mean": trimmed_mean,
        "winsor_std": std,
        "lower_cvar": lower_cvar,
        "upper_cvar": upper_cvar,
        "winsor_skew": skew,
        "winsor_excess": excess,
    }
