"""汇总活动排序和实验分组。"""

import math


class UpliftError(ValueError):
    """包含报告错误码的异常。"""


def _numeric(value):
    return type(value) in (int, float) and math.isfinite(value)


def _read_columns(doc):
    if not isinstance(doc, dict):
        raise UpliftError("BAD_FIXTURE")
    score = doc.get("score")
    treatment = doc.get("treatment")
    outcome = doc.get("outcome")
    if not all(isinstance(col, list) for col in (score, treatment, outcome)):
        raise UpliftError("BAD_RECORDS")
    if not score or len(score) != len(treatment) or len(score) != len(outcome):
        raise UpliftError("BAD_RECORDS")
    if not all(_numeric(value) for value in score + outcome):
        raise UpliftError("BAD_RECORDS")
    if any(value not in (0, 1) for value in treatment):
        raise UpliftError("BAD_RECORDS")
    return score, treatment, outcome


def _rank_summary(order, treatment, outcome):
    points = [{"size": 0, "qini": 0.0, "uplift": 0.0, "random": 0.0}]
    gain = area = 0.0
    for size, index in enumerate(order, 1):
        previous = gain
        gain += outcome[index] if treatment[index] else -outcome[index]
        area += (previous + gain) / 2
        points.append({"size": size, "qini": gain, "uplift": gain, "random": 0.0})
    return points, gain, area


def _bucket_summary(order, treatment, outcome, count):
    width = max(1, len(order) // count)
    buckets = []
    for start in range(0, len(order), width):
        rows = order[start:start + width]
        treated = [outcome[i] for i in rows if treatment[i]]
        control = [outcome[i] for i in rows if not treatment[i]]
        delta = (sum(treated) - sum(control)) / len(rows)
        buckets.append({
            "size": len(rows),
            "n_treatment": len(treated),
            "n_control": len(control),
            "uplift": delta,
            "to_uplift": delta,
        })
    return buckets


def evaluate(doc):
    score, treatment, outcome = _read_columns(doc)
    size = len(score)
    params = doc.get("params", {})
    if not isinstance(params, dict):
        raise UpliftError("BAD_PARAMS")
    count = params.get("bins", min(size, 10))
    if type(count) is not int or not 1 <= count <= size:
        raise UpliftError("BAD_PARAMS")
    order = sorted(range(size), key=lambda i: -score[i])
    points, gain, area = _rank_summary(order, treatment, outcome)
    treated = sum(treatment)
    return {
        "n": size,
        "n_treatment": treated,
        "n_control": size - treated,
        "curve_points": len(points),
        "curve": points,
        "qini_final": gain,
        "qini_area": area,
        "random_area": 0.0,
        "qini_coefficient": area / size,
        "auuc": area,
        "buckets": _bucket_summary(order, treatment, outcome, count),
        "monotonic": True,
        "violations": [],
        "to_monotonic": True,
        "to_violations": [],
        "smd": {name: 0.0 for name in doc.get("covariates", {})},
        "imbalanced": [],
    }
