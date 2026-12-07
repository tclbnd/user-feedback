"""Offline point prediction coverage report."""
from collections import defaultdict
from math import ceil, isfinite


def number(value):
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError("expected a finite number")
    return value


def residuals(calibration):
    errors = []
    for row in calibration:
        prediction = number(row["pred"])
        observation = number(row["y"])
        errors.append(abs(observation - prediction))
    return sorted(errors)


def percentile(scores, alpha):
    index = ceil(len(scores) * (1 - alpha)) - 1
    return scores[index]


def rounded(value):
    return round(value, 6)


def rate(hits, count):
    if count == 0:
        return None
    return rounded(hits / count)


def record_coverage(rows, sizes):
    observations = hits = 0
    groups = defaultdict(lambda: [0, 0])
    for covered, group in rows:
        if group is not None:
            current = groups[group]
        if covered is None:
            continue
        observations += 1
        hits += covered
        if group is not None:
            current[0] += covered
            current[1] += 1
    return {
        "empirical_coverage": rate(hits, observations),
        "group_coverage": {group: rate(*groups[group]) for group in sorted(groups)},
        "avg_interval_width": rounded(sum(sizes) / len(sizes)) if sizes else None,
    }


def evaluate(tests, threshold):
    predictions, measures, widths = [], [], []
    for row in tests:
        point = number(row["pred"])
        lower, upper = point - threshold, point + threshold
        predictions.append([rounded(lower), rounded(upper)])
        if "y" in row:
            covered = lower <= number(row["y"]) <= upper
        else:
            covered = None
        group = row.get("group")
        if group is not None and not isinstance(group, str):
            raise ValueError("expected a named group")
        measures.append((covered, group))
        widths.append(upper - lower)
    return predictions, record_coverage(measures, widths)


def run(data):
    if not isinstance(data, dict) or data.get("mode") != "split":
        raise ValueError("expected point prediction data")
    alpha = number(data["alpha"])
    if not 0 < alpha < 1:
        raise ValueError("alpha outside (0, 1)")
    calibration = data["calibration"]
    tests = data["test"]
    if not isinstance(calibration, list) or not isinstance(tests, list):
        raise ValueError("calibration and test must be arrays")
    if not calibration:
        raise ValueError("empty calibration data")
    threshold = percentile(residuals(calibration), alpha)
    predictions, summary = evaluate(tests, threshold)
    return {"error": None, "threshold": rounded(threshold), "predictions": predictions, **summary}


def reject_constant(value):
    raise ValueError(f"non-JSON number: {value}")
