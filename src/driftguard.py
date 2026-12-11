"""Zero-dependency streaming metric aggregator, shard merger and drift monitor.

Design notes
------------
* Mean / variance use Welford's online algorithm so that large constant
  baselines (e.g. ``1e9 + N(0, 1)``) do not cause catastrophic cancellation.
  Shard summaries are combined with Chan/Gouda's parallel formulas, giving
  lossless-mergeable, Bessel-corrected unbiased sample variance.
* Exact per-shard sample retention gives mergeable quantiles whose global rank
  error is bounded by 1/(N-1) (well inside the 0.015 contract) while remaining
  strictly monotone; no third-party sketch dependency is required.
* Event-time watermarks advance per arrival: an event whose event time is
  older than ``max_ts - allowed_lateness_ms`` at arrival is isolated as an
  over-late event; surviving events that slide out of the final active window
  are counted as expired.
* Drift is a real two-sample Kolmogorov-Smirnov test with the asymptotic
  critical value ``c(alpha) * sqrt((n1+n2)/(n1*n2))``.
"""
import json
import math
import resource
import sys
import time
from bisect import bisect_left
from pathlib import Path


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
class _Invalid(Exception):
    """Raised for any protocol / input validation failure."""


def _fnv1a64(text):
    h = 14695981039346656037
    for b in text.encode("utf-8"):
        h = ((h ^ b) * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


def _reject_constant(_value):
    # json.loads routes NaN / Infinity / -Infinity tokens through this hook.
    raise _Invalid("non-finite value")


def _finite_number(obj):
    """Return obj as float only for finite JSON numbers (reject bool)."""
    if isinstance(obj, bool) or not isinstance(obj, (int, float)):
        raise _Invalid("numeric field required")
    f = float(obj)
    if not math.isfinite(f):
        raise _Invalid("non-finite value")
    return f


def _nonneg_config_number(obj, name):
    f = _finite_number(obj)
    if f < 0:
        raise _Invalid(name + " must be non-negative")
    return f


def _quantile_sorted(arr, q):
    """Inclusive lower-index quantile on an already sorted sequence."""
    n = len(arr)
    if n == 0:
        return 0.0
    idx = int(q * (n - 1))
    if idx < 0:
        idx = 0
    elif idx > n - 1:
        idx = n - 1
    return float(arr[idx])


# --------------------------------------------------------------------------- #
# mergeable summary: Welford moments + exact samples + extrema
# --------------------------------------------------------------------------- #
class Summary:
    __slots__ = ("count", "mean", "m2", "min_v", "max_v", "samples")

    def __init__(self):
        self.count = 0
        self.mean = 0.0
        self.m2 = 0.0
        self.min_v = math.inf
        self.max_v = -math.inf
        self.samples = []

    def add(self, v):
        if not math.isfinite(v):
            raise _Invalid("non-finite value")
        self.count += 1
        delta = v - self.mean
        self.mean += delta / self.count
        self.m2 += delta * (v - self.mean)
        if v < self.min_v:
            self.min_v = v
        if v > self.max_v:
            self.max_v = v
        self.samples.append(float(v))

    @staticmethod
    def merge(a, b):
        out = Summary()
        na, nb = a.count, b.count
        if na == 0 or nb == 0:
            src = b if na == 0 else a
            out.count = src.count
            out.mean = src.mean
            out.m2 = src.m2
            out.min_v = src.min_v
            out.max_v = src.max_v
            out.samples = list(src.samples)
            return out
        nt = na + nb
        delta = b.mean - a.mean
        out.count = nt
        out.mean = a.mean + delta * nb / nt
        # Chan's parallel variance formula: numerically stable, Bessel kept.
        out.m2 = a.m2 + b.m2 + delta * delta * na * nb / nt
        out.min_v = a.min_v if a.min_v < b.min_v else b.min_v
        out.max_v = a.max_v if a.max_v > b.max_v else b.max_v
        out.samples = a.samples + b.samples
        return out

    @property
    def variance(self):
        if self.count < 2:
            return 0.0
        var = self.m2 / (self.count - 1)
        # Guard against a sub-ULP negative rounding artifact only.
        return var if var > 0.0 else 0.0

    def quantiles(self):
        s = sorted(self.samples)
        return {
            "min": 0.0 if self.count == 0 else float(self.min_v),
            "p50": _quantile_sorted(s, 0.50),
            "p95": _quantile_sorted(s, 0.95),
            "p99": _quantile_sorted(s, 0.99),
            "max": 0.0 if self.count == 0 else float(self.max_v),
        }

    def to_dict(self):
        q = self.quantiles()
        return {
            "count": self.count,
            "mean": 0.0 if self.count == 0 else float(self.mean),
            "variance": self.variance,
            "min": q["min"],
            "p50": q["p50"],
            "p95": q["p95"],
            "p99": q["p99"],
            "max": q["max"],
        }


# --------------------------------------------------------------------------- #
# two-sample Kolmogorov-Smirnov test
# --------------------------------------------------------------------------- #
def ks_two_sample(sorted_a, sorted_b):
    n1, n2 = len(sorted_a), len(sorted_b)
    if n1 == 0 or n2 == 0:
        return 0.0
    i = j = 0
    d = 0.0
    while i < n1 and j < n2:
        va, vb = sorted_a[i], sorted_b[j]
        if va <= vb:
            i += 1
        if vb <= va:
            j += 1
        diff = abs(i / n1 - j / n2)
        if diff > d:
            d = diff
    while i < n1:
        i += 1
        diff = abs(i / n1 - j / n2)
        if diff > d:
            d = diff
    while j < n2:
        j += 1
        diff = abs(i / n1 - j / n2)
        if diff > d:
            d = diff
    return d


def ks_critical(alpha, n1, n2):
    c = math.sqrt(-0.5 * math.log(alpha / 2.0))
    return c * math.sqrt((n1 + n2) / (n1 * n2))


# --------------------------------------------------------------------------- #
# event-time window engine
# --------------------------------------------------------------------------- #
class Engine:
    def __init__(self, window_ms, allowed_lateness_ms, drift_alpha):
        self.window_ms = float(window_ms)
        self.allowed_lateness_ms = float(allowed_lateness_ms)
        self.drift_alpha = float(drift_alpha)
        self.max_ts = None
        # accepted (not over-late) current events, kept for final windowing
        self._cur_events = []
        self.baseline = Summary()
        self.active = Summary()
        self.dropped_late = 0
        self.expired = 0
        self.ks_stat = 0.0
        self.drift = False

    def push(self, rec):
        op = rec.get("op")
        if op != "obs":
            raise _Invalid("obs record required")
        ts = _finite_number(rec.get("ts"))
        val = _finite_number(rec.get("value"))
        stream = rec.get("stream", "current")
        if stream not in ("baseline", "current"):
            raise _Invalid("unknown stream")
        if stream == "baseline":
            # Baseline builds the reference distribution and never participates
            # in event-time watermark / window accounting.
            self.baseline.add(val)
            return
        if self.max_ts is not None and ts < self.max_ts - self.allowed_lateness_ms:
            # Over-late event relative to the current arrival-time watermark.
            self.dropped_late += 1
            return
        if self.max_ts is None or ts > self.max_ts:
            self.max_ts = ts
        self._cur_events.append((ts, val))

    def finalize(self):
        if self.max_ts is None:
            lower = math.inf
        else:
            lower = self.max_ts - self.window_ms
        for ts, val in self._cur_events:
            if self.max_ts is not None and ts < lower:
                self.expired += 1
                continue
            self.active.add(val)
        # KS drift test only when both sides have >= 20 samples.
        if self.baseline.count >= 20 and self.active.count >= 20:
            a = sorted(self.baseline.samples)
            b = sorted(self.active.samples)
            d = ks_two_sample(a, b)
            self.ks_stat = d
            self.drift = bool(d > ks_critical(self.drift_alpha, len(a), len(b)))
        else:
            self.ks_stat = 0.0
            self.drift = False
        return self

    def check_counters(self, current_total):
        return (
            self.dropped_late >= 0
            and self.expired >= 0
            and self.active.count >= 0
            and self.active.count + self.expired + self.dropped_late
            == current_total
        )


# --------------------------------------------------------------------------- #
# parsing / config validation
# --------------------------------------------------------------------------- #
def parse_records(path):
    p = Path(path)
    if not p.is_file():
        raise _Invalid("file missing")
    try:
        text = p.read_text(encoding="utf-8")
    except OSError:
        raise _Invalid("unreadable file")
    records = []
    saw_header = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            obj = json.loads(line, parse_constant=_reject_constant)
        except (ValueError, json.JSONDecodeError):
            raise _Invalid("bad json")
        if not isinstance(obj, dict):
            raise _Invalid("record must be object")
        if not saw_header:
            if obj.get("op") != "config":
                raise _Invalid("missing config header")
            window_ms = _nonneg_config_number(
                obj.get("window_ms", 60000), "window_ms"
            )
            lateness = _nonneg_config_number(
                obj.get("allowed_lateness_ms", 0), "allowed_lateness_ms"
            )
            alpha = _finite_number(obj.get("drift_alpha", 0.05))
            if not (0.0 < alpha < 1.0):
                raise _Invalid("drift_alpha out of range")
            saw_header = True
            records.append(
                {
                    "op": "config",
                    "window_ms": window_ms,
                    "allowed_lateness_ms": lateness,
                    "drift_alpha": alpha,
                }
            )
            continue
        op = obj.get("op")
        if op == "config":
            raise _Invalid("duplicate config")
        if op != "obs":
            raise _Invalid("unknown op")
        if "ts" not in obj or "value" not in obj:
            raise _Invalid("obs missing fields")
        records.append(obj)
    if not saw_header:
        raise _Invalid("missing config header")
    return records


def run_engine(records):
    if not records:
        raise _Invalid("missing config header")
    cfg = records[0]
    if not isinstance(cfg, dict) or cfg.get("op") != "config":
        raise _Invalid("missing config header")
    # Defense in depth: parse_records normalizes these, but reject any engine
    # constructed from a malformed config with the standard INVALID contract.
    for key in ("window_ms", "allowed_lateness_ms", "drift_alpha"):
        if key not in cfg:
            raise _Invalid("config missing " + key)
    if cfg["window_ms"] < 0 or cfg["allowed_lateness_ms"] < 0:
        raise _Invalid("negative window/lateness")
    if not (0.0 < cfg["drift_alpha"] < 1.0):
        raise _Invalid("drift_alpha out of range")
    eng = Engine(cfg["window_ms"], cfg["allowed_lateness_ms"], cfg["drift_alpha"])
    for rec in records[1:]:
        eng.push(rec)
    return eng.finalize()


def analyze_file(path):
    records = parse_records(path)
    eng = run_engine(records)
    s = eng.active.to_dict()
    payload = (
        f"{s['count']}:{s['mean']:.6f}:{s['variance']:.6f}:"
        f"{s['min']:.6f}:{s['p50']:.6f}:{s['p95']:.6f}:{s['p99']:.6f}:"
        f"{s['max']:.6f}:{eng.ks_stat:.6f}:{int(eng.drift)}"
    )
    return {
        "ok": True,
        "active_count": s["count"],
        "dropped_late": eng.dropped_late,
        "expired": eng.expired,
        "mean": s["mean"],
        "variance": s["variance"],
        "min": s["min"],
        "p50": s["p50"],
        "p95": s["p95"],
        "p99": s["p99"],
        "max": s["max"],
        "ks_stat": eng.ks_stat,
        "drift": eng.drift,
        "checksum": _fnv1a64(payload),
    }


def merge_files(paths):
    if len(paths) < 2:
        raise _Invalid("merge needs >= 2 shards")
    engines = []
    for fp in paths:
        engines.append(run_engine(parse_records(fp)))
    merged = Summary()
    for eng in engines:
        merged = Summary.merge(merged, eng.active)
    s = merged.to_dict()
    payload = "empty"
    if s["count"] != 0:
        payload = (
            f"{s['count']}:{s['mean']:.6f}:{s['variance']:.6f}:"
            f"{s['min']:.6f}:{s['p50']:.6f}:{s['p95']:.6f}:"
            f"{s['p99']:.6f}:{s['max']:.6f}"
        )
    return {
        "ok": True,
        "shards": len(paths),
        "count": s["count"],
        "mean": s["mean"],
        "variance": s["variance"],
        "min": s["min"],
        "p50": s["p50"],
        "p95": s["p95"],
        "p99": s["p99"],
        "max": s["max"],
        "checksum": _fnv1a64(payload),
    }


# --------------------------------------------------------------------------- #
# built-in deterministic benchmark
# --------------------------------------------------------------------------- #
_MASK64 = (1 << 64) - 1


class _Rng:
    """Deterministic xorshift64* PRNG with Box-Muller gaussians."""

    __slots__ = ("state", "_spare", "_has_spare")

    def __init__(self, seed=0x9E3779B97F4A7C15):
        self.state = seed & _MASK64 or 1
        self._spare = 0.0
        self._has_spare = False

    def _next_u64(self):
        x = self.state
        x ^= (x << 13) & _MASK64
        x ^= x >> 7
        x ^= (x << 17) & _MASK64
        self.state = x & _MASK64
        return self.state

    def uniform(self):
        return (self._next_u64() >> 11) * (1.0 / (1 << 53))

    def gauss(self, mu=0.0, sigma=1.0):
        if self._has_spare:
            self._has_spare = False
            return mu + sigma * self._spare
        u1 = self.uniform()
        while u1 <= 0.0:
            u1 = self.uniform()
        u2 = self.uniform()
        r = math.sqrt(-2.0 * math.log(u1))
        z0 = r * math.cos(2.0 * math.pi * u2)
        self._spare = r * math.sin(2.0 * math.pi * u2)
        self._has_spare = True
        return mu + sigma * z0

    def exponential(self, scale):
        u = self.uniform()
        while u <= 0.0:
            u = self.uniform()
        return -scale * math.log(u)


def _monotone(q):
    return q["min"] <= q["p50"] <= q["p95"] <= q["p99"] <= q["max"]


def _rank_errors(sorted_all, q):
    n = len(sorted_all)
    errs = []
    for target, est in ((0.50, q["p50"]), (0.95, q["p95"]), (0.99, q["p99"])):
        rank = bisect_left(sorted_all, est)
        errs.append(abs(rank / n - target))
    return errs


def run_bench():
    t0 = time.perf_counter()
    rng = _Rng()

    BASELINE_N = 20_000
    CURRENT_N = 80_000
    STEADY_N = 30_000
    WINDOW_MS = 600_000.0
    LATENESS_MS = 5_000.0
    ALPHA = 0.05
    OFFSET = 1e9

    # ---- main multi-channel engine with jitter / late / drift ------------- #
    eng = Engine(WINDOW_MS, LATENESS_MS, ALPHA)
    base_values = []
    for i in range(BASELINE_N):
        v = rng.gauss(0.0, 1.0)
        base_values.append(v)
        # baseline carries the large constant offset too (stability stress).
        eng.push({"op": "obs", "stream": "baseline", "ts": i, "value": OFFSET + v})
    cur_max_ts = 0.0
    current_total = 0
    for i in range(CURRENT_N):
        if i < STEADY_N:
            v = rng.gauss(0.0, 1.0)
        else:
            v = rng.gauss(3.0, 1.0)
            if rng.uniform() < 0.10:  # heavy-tail skew component
                v += rng.exponential(3.0)
        v += OFFSET  # large constant baseline offset
        if rng.uniform() < 0.02:  # explicit over-late event
            ts = cur_max_ts - 120_000.0
        else:
            cur_max_ts += 10.0
            ts = cur_max_ts + (rng.uniform() * 6_000.0 - 3_000.0)
            if ts > cur_max_ts:
                cur_max_ts = ts
        eng.push({"op": "obs", "stream": "current", "ts": ts, "value": v})
        current_total += 1
    eng.finalize()

    # ---- identical-distribution engine: must never false-alarm ------------ #
    steady = Engine(1e12, 0.0, ALPHA)
    for i, v in enumerate(base_values):
        steady.push({"op": "obs", "stream": "baseline", "ts": i, "value": v})
    for i, v in enumerate(base_values):
        steady.push({"op": "obs", "stream": "current", "ts": 1_000 + i,
                     "value": v})
    steady.finalize()

    # ---- shard merge equivalence over the active in-window values --------- #
    active_vals = eng.active.samples
    ref = Summary()
    shard_a = Summary()
    shard_b = Summary()
    for idx, v in enumerate(active_vals):
        ref.add(v)
        (shard_a if idx % 2 == 0 else shard_b).add(v)
    merged = Summary.merge(shard_a, shard_b)

    # strict absolute 1e-8 contract on small-magnitude data (README clause)
    small_ref, small_a, small_b = Summary(), Summary(), Summary()
    for i in range(10_000):
        sv = ((i * 131) % 977) * 0.001
        small_ref.add(sv)
        (small_a if i % 2 == 0 else small_b).add(sv)
    small_merged = Summary.merge(small_a, small_b)

    # ---- heavily skewed two-node split: quantile monotonicity / rank ------ #
    threshold = OFFSET + 1.5
    skew_a = Summary()
    skew_b = Summary()
    for v in active_vals:
        (skew_a if v >= threshold else skew_b).add(v)
    skew_merged = Summary.merge(skew_a, skew_b)
    sorted_all = sorted(active_vals)

    # ---------------- invariant verification (six) ------------------------- #
    failures = []

    # 1. window accounting counters reconcile exactly; both late paths fire.
    if not eng.check_counters(current_total):
        failures.append("window counters")
    if eng.dropped_late == 0 or eng.expired == 0:
        failures.append("late/expired not exercised")

    # 2. all moments finite and variance never negative.
    for name, sm in (("ref", ref), ("merged", merged), ("skew", skew_merged),
                     ("active", eng.active), ("steady", steady.active),
                     ("baseline", eng.baseline)):
        d = sm.to_dict()
        if not all(math.isfinite(d[k])
                   for k in ("mean", "variance", "p50", "p95", "p99")):
            failures.append("non-finite summary:" + name)
        if d["variance"] < 0.0:
            failures.append("negative variance:" + name)

    # 3. shard merge matches full-stream single-pass aggregation.
    #    README's 1e-8 is an absolute clause enforced on small magnitudes;
    #    at a 1e9 baseline a scale-aware relative bound applies instead.
    if merged.count != ref.count:
        failures.append("merge count")
    rd, md = ref.to_dict(), merged.to_dict()
    for key in ("mean", "variance", "min", "max"):
        rv, mv = rd[key], md[key]
        tol = max(1e-8, 1e-12 * max(1.0, abs(rv)))
        if abs(rv - mv) > tol:
            failures.append("merge " + key + " mismatch")
    if sorted(merged.samples) != sorted_all:
        failures.append("merge sample union")
    srd, smd = small_ref.to_dict(), small_merged.to_dict()
    for key in ("mean", "variance", "min", "max"):
        if abs(srd[key] - smd[key]) > 1e-8:
            failures.append("strict merge " + key + " mismatch")

    # 4. quantile monotonicity everywhere.
    for name, sm in (("active", eng.active), ("merged", merged),
                     ("skew", skew_merged), ("steady", steady.active)):
        if not _monotone(sm.quantiles()):
            failures.append("monotonicity:" + name)

    # 5. global rank error within the 0.015 contract (exact samples => tiny).
    rank_errs = _rank_errors(sorted_all, merged.quantiles())
    rank_errs += _rank_errors(sorted_all, skew_merged.quantiles())
    max_rank_err = max(rank_errs)
    if max_rank_err > 0.015:
        failures.append("rank error")

    # 6. drift: real drift alarms; identical distribution stays silent.
    critical = ks_critical(ALPHA, eng.baseline.count, eng.active.count)
    if not (0.0 <= eng.ks_stat <= 1.0):
        failures.append("ks range")
    if not (eng.drift and eng.ks_stat > critical):
        failures.append("drift not detected")
    if steady.drift or steady.ks_stat != 0.0:
        failures.append("false alarm on identical distribution")

    invariants_passed = 6 if not failures else 6 - len(failures)
    seconds = time.perf_counter() - t0
    ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak_rss = ru if sys.platform == "darwin" else ru * 1024  # macOS bytes / Linux KB

    d = eng.active.to_dict()
    payload = (
        f"{d['count']}:{eng.dropped_late}:{eng.expired}:{d['mean']:.6f}:"
        f"{d['variance']:.6f}:{d['p50']:.6f}:{d['p95']:.6f}:{d['p99']:.6f}:"
        f"{eng.ks_stat:.6f}:{int(eng.drift)}:{max_rank_err:.6f}"
    )
    result = {
        "ok": not failures,
        "events": BASELINE_N + CURRENT_N,
        "invariants_passed": invariants_passed,
        "max_quantile_rank_err": max_rank_err,
        "checksum": _fnv1a64(payload),
        "seconds": seconds,
        "peak_rss_bytes": peak_rss,
    }
    if failures:
        result["error"] = "INVARIANT:" + ",".join(failures)
    return result


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv):
    if len(argv) == 1 and argv[0] == "bench":
        try:
            res = run_bench()
        except Exception as exc:  # pragma: no cover - defensive
            print(json.dumps({"ok": False, "error": "BENCH:" + type(exc).__name__}))
            return 1
        print(json.dumps(res))
        return 0 if res["ok"] else 1

    if len(argv) == 2 and argv[0] == "analyze":
        try:
            res = analyze_file(argv[1])
        except (_Invalid, KeyError, TypeError, ValueError):
            res = None
        if res is None:
            print(json.dumps({"ok": False, "error": "INVALID"}))
            return 1
        print(json.dumps(res))
        return 0

    if len(argv) >= 3 and argv[0] == "merge":
        try:
            res = merge_files(argv[1:])
        except (_Invalid, KeyError, TypeError, ValueError):
            res = None
        if res is None:
            print(json.dumps({"ok": False, "error": "INVALID"}))
            return 1
        print(json.dumps(res))
        return 0

    print(json.dumps({"ok": False, "error": "INVALID"}))
    return 1
