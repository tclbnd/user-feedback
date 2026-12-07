"""Summarize metric streams and binned snapshots."""

import argparse
import bisect
import json
import math
from pathlib import Path


def adwin(fixture):
    samples = fixture["samples"]
    return {"events": [], "length": len(samples), "mean": sum(samples) / len(samples)}


def page_hinkley(fixture):
    threshold = fixture.get("threshold", 50)
    delta = fixture.get("delta_mag", 0.005)
    minimum = fixture.get("min_samples", 30)
    mean, total, low = 0.0, 0.0, 0.0
    events = []
    for step, sample in enumerate(fixture["samples"], 1):
        total += sample - mean - delta
        mean += (sample - mean) / step
        low = min(low, total)
        score = total - low
        if step >= minimum and score > threshold:
            events.append({"step": step, "direction": "increase", "score": score})
    return {"events": events}


def counts(values, edges):
    result = [0] * (len(edges) + 1)
    for value in values:
        result[bisect.bisect_left(edges, value)] += 1
    return result


def psi(fixture):
    edges = fixture.get("edges", [])
    baseline, current = fixture["baseline"], fixture["current"]
    old_counts, new_counts = counts(baseline, edges), counts(current, edges)
    contributions = []
    for old, new in zip(old_counts, new_counts):
        expected = max(old / len(baseline), 1e-6)
        actual = max(new / len(current), 1e-6)
        contributions.append((actual - expected) * math.log(actual / expected))
    return {
        "edges": edges,
        "baseline_counts": old_counts,
        "current_counts": new_counts,
        "contributions": contributions,
        "value": sum(contributions),
        "band": "stable",
    }


def csi(fixture):
    return {"features": {name: psi(item) for name, item in fixture["features"].items()}}


OPERATIONS = {"adwin": adwin, "page_hinkley": page_hinkley, "psi": psi, "csi": csi}


def audit(fixture):
    operation = OPERATIONS[fixture["algorithm"]]
    return operation(fixture)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        report = audit(json.loads(args.fixture.read_text(encoding="utf-8")))
        output = json.dumps(report, ensure_ascii=False, allow_nan=False)
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError):
        print(json.dumps({"error": {"code": "BAD_FIXTURE"}}))
        return 1
    print(output)
    return 0
