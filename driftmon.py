"""Summarize metric streams and binned snapshots.

Streaming drift monitoring (ADWIN, Page-Hinkley) and distribution audits
(PSI / CSI) over UTF-8 JSON fixtures.  Validation failures carry stable
error codes so log lines can be traced back to the offending input.
"""

import argparse
import bisect
import json
import math
from pathlib import Path


class DriftmonError(Exception):
    """Validation failure carrying a stable error code for JSON output."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------------------
# validation helpers
# ---------------------------------------------------------------------------

def _is_number(value):
    # bool is a subclass of int but is never an acceptable numeric input.
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _finite_number(value, code):
    if not _is_number(value):
        raise DriftmonError("BAD_FIXTURE")
    if not math.isfinite(value):
        raise DriftmonError(code)
    return float(value)


def _series(values, bounded=False):
    """Validate and return a finite numeric series, optionally in [0, 1]."""
    if not isinstance(values, list):
        raise DriftmonError("BAD_FIXTURE")
    if not values:
        raise DriftmonError("EMPTY_SAMPLE")
    cleaned = []
    for value in values:
        number = _finite_number(value, "NON_FINITE")
        if bounded and not (0.0 <= number <= 1.0):
            raise DriftmonError("OUT_OF_RANGE")
        cleaned.append(number)
    return cleaned


def _param(fixture, name, default, code, predicate):
    value = fixture.get(name, default)
    if not predicate(value):
        raise DriftmonError(code)
    return value


# ---------------------------------------------------------------------------
# ADWIN (Bifet & Gavalda, 2007), paper section 3.2 Hoeffding bound
# ---------------------------------------------------------------------------

def _adwin_epsilon(length_left, length_right, delta):
    """Hoeffding bound epsilon_c for two windows of the given lengths."""
    total = length_left + length_right
    # m is the paper's harmonic quantity 1 / (1/|W0| + 1/|W1|).
    return math.sqrt((2.0 / total)
                     * math.log(4.0 * total / delta)
                     * (1.0 / length_left + 1.0 / length_right))


def adwin(fixture):
    delta = _param(
        fixture, "delta", 0.002, "BAD_DELTA",
        lambda v: _is_number(v) and math.isfinite(v) and 0.0 < float(v) < 1.0,
    )
    samples = _series(fixture["samples"], bounded=True)

    window = []
    prefix = [0.0]  # prefix[i] == sum(window[:i])
    events = []

    for step, sample in enumerate(samples, 1):
        window.append(sample)
        prefix.append(prefix[-1] + sample)

        changed = False
        while True:
            size = len(window)
            best = None  # smallest k = shortest old side among cutting splits
            for k in range(1, size):
                left_mean = prefix[k] / k
                right_mean = (prefix[size] - prefix[k]) / (size - k)
                bound = _adwin_epsilon(k, size - k, delta)
                if abs(left_mean - right_mean) >= bound and (best is None or k < best):
                    best = k
            if best is None:
                break
            # Drop the old side of the chosen cut, then re-check the window.
            del window[:best]
            prefix = [0.0]
            for value in window:
                prefix.append(prefix[-1] + value)
            changed = True

        if changed:
            length = len(window)
            events.append({
                "step": step,
                "length": length,
                "mean": prefix[length] / length,
            })

    return {
        "events": events,
        "length": len(window),
        "mean": prefix[-1] / len(window),
    }


# ---------------------------------------------------------------------------
# Page-Hinkley mean drift test, one or both directions
# ---------------------------------------------------------------------------

def page_hinkley(fixture):
    threshold = _param(
        fixture, "threshold", 50.0, "BAD_THRESHOLD",
        lambda v: _is_number(v) and math.isfinite(v) and float(v) > 0.0,
    )
    delta_mag = _param(
        fixture, "delta_mag", 0.005, "BAD_DELTA_MAG",
        lambda v: _is_number(v) and math.isfinite(v) and float(v) >= 0.0,
    )
    minimum = _param(
        fixture, "min_samples", 30, "BAD_MIN_SAMPLES",
        lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 1,
    )
    direction = fixture.get("direction", "increase")
    if direction not in ("increase", "decrease", "both"):
        raise DriftmonError("BAD_DIRECTION")
    reset_on_drift = fixture.get("reset_on_drift", True)
    if not isinstance(reset_on_drift, bool):
        raise DriftmonError("BAD_FIXTURE")
    samples = _series(fixture["samples"])

    wanted = ("increase", "decrease") if direction == "both" else (direction,)
    states = {
        name: {"mean": 0.0, "cum": 0.0, "extreme": 0.0, "armed": True}
        for name in wanted
    }

    events = []
    for step, sample in enumerate(samples, 1):
        fired = []
        for name in wanted:
            state = states[name]
            if name == "increase":
                state["cum"] += sample - state["mean"] - delta_mag
            else:
                state["cum"] += state["mean"] - sample - delta_mag
            state["mean"] += (sample - state["mean"]) / step
            if state["cum"] < state["extreme"]:
                state["extreme"] = state["cum"]
            score = state["cum"] - state["extreme"]

            if step < minimum or score <= threshold:
                # Re-arm once the statistic falls back below the threshold,
                # so a later crossing alarms again in non-reset mode.
                state["armed"] = True
            elif state["armed"]:
                state["armed"] = False
                fired.append({"step": step, "direction": name, "score": score})
                if reset_on_drift:
                    state["mean"] = 0.0
                    state["cum"] = 0.0
                    state["extreme"] = 0.0
                    state["armed"] = True

        # When both directions are watched, increase is reported first.
        for name in wanted:
            events.extend(event for event in fired if event["direction"] == name)

    return {"events": events}


# ---------------------------------------------------------------------------
# PSI distribution audit and per-feature CSI
# ---------------------------------------------------------------------------

def _quantile_edges(values, bins):
    """R type-7 linear quantile cut points, with duplicates merged."""
    ordered = sorted(values)
    size = len(ordered)
    edges = []
    for index in range(1, bins):
        position = index * (size - 1) / bins
        lower = math.floor(position)
        fraction = position - lower
        cut = ordered[lower] + fraction * (ordered[lower + 1] - ordered[lower])
        if not edges or cut != edges[-1]:
            edges.append(float(cut))
    return edges


def _bin_counts(values, edges):
    """Left-closed/right-open bins; the outer bins extend to +/- infinity."""
    result = [0] * (len(edges) + 1)
    for value in values:
        result[bisect.bisect_right(edges, value)] += 1
    return result


def psi(fixture):
    baseline = _series(fixture["baseline"])
    current = _series(fixture["current"])
    bins_arg = fixture.get("bins", 10)
    if not isinstance(bins_arg, int) or isinstance(bins_arg, bool) or bins_arg < 1:
        raise DriftmonError("BAD_BINS")
    epsilon = _param(
        fixture, "epsilon", 1e-6, "BAD_EPSILON",
        lambda v: _is_number(v) and math.isfinite(v) and 0.0 < float(v) < 0.5,
    )

    if "edges" in fixture:
        raw_edges = fixture["edges"]
        if not isinstance(raw_edges, list):
            raise DriftmonError("BAD_FIXTURE")
        edges = [_finite_number(edge, "BAD_FIXTURE") for edge in raw_edges]
        if any(edges[i] >= edges[i + 1] for i in range(len(edges) - 1)):
            raise DriftmonError("BAD_FIXTURE")
    else:
        edges = _quantile_edges(baseline, bins_arg)

    baseline_counts = _bin_counts(baseline, edges)
    current_counts = _bin_counts(current, edges)

    contributions = []
    for old, new in zip(baseline_counts, current_counts):
        # Original denominators are retained; epsilon only rescues zero bins.
        expected = max(old / len(baseline), epsilon)
        actual = max(new / len(current), epsilon)
        try:
            contributions.append((actual - expected) * math.log(actual / expected))
        except (OverflowError, ValueError):
            raise DriftmonError("NUMERIC_OVERFLOW")

    value = sum(contributions)
    if not math.isfinite(value):
        raise DriftmonError("NUMERIC_OVERFLOW")
    if value < 0.1:
        band = "stable"
    elif value < 0.25:
        band = "moderate"
    else:
        band = "significant"

    return {
        "edges": edges,
        "baseline_counts": baseline_counts,
        "current_counts": current_counts,
        "contributions": contributions,
        "value": value,
        "band": band,
    }


def csi(fixture):
    features = fixture.get("features")
    if not isinstance(features, dict) or not features:
        raise DriftmonError("BAD_FIXTURE")
    return {"features": {name: psi(item) for name, item in features.items()}}


OPERATIONS = {"adwin": adwin, "page_hinkley": page_hinkley, "psi": psi, "csi": csi}


def audit(fixture):
    if not isinstance(fixture, dict):
        raise DriftmonError("BAD_FIXTURE")
    operation = OPERATIONS.get(fixture.get("algorithm"))
    if operation is None:
        raise DriftmonError("BAD_ALGORITHM")
    return operation(fixture)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        report = audit(json.loads(args.fixture.read_text(encoding="utf-8")))
        output = json.dumps(report, ensure_ascii=False, allow_nan=False)
    except DriftmonError as exc:
        print(json.dumps({"error": {"code": exc.code}}))
        return 1
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError):
        print(json.dumps({"error": {"code": "BAD_FIXTURE"}}))
        return 1
    print(output)
    return 0
