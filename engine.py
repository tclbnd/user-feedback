"""Analysis engine and per-group timelines."""
import bisect
import ctypes as ct
import math
import struct
from dataclasses import dataclass
from pathlib import Path

RECORD = struct.Struct("<diid")
NATIVE = ct.CDLL(str(Path(__file__).with_name("libsurvcore.dylib")))
NATIVE.surv_limits.argtypes = [ct.c_size_t, ct.c_size_t]
NATIVE.surv_limits.restype = ct.c_int
NATIVE.surv_tick.argtypes = [ct.c_double]
NATIVE.surv_tick.restype = ct.c_double
tick = NATIVE.surv_tick


class Curve(ct.Structure):
    _fields_ = [(name, ct.c_double) for name in ("survival", "greenwood", "area", "time")]


NATIVE.surv_advance.argtypes = [ct.POINTER(Curve), ct.c_double, ct.c_double, ct.c_double]
NATIVE.surv_advance.restype = ct.c_double
advance = NATIVE.surv_advance
NATIVE.surv_joint.argtypes = [ct.c_double, ct.c_double, ct.c_double, ct.c_int]
NATIVE.surv_joint.restype = ct.c_double
joint = NATIVE.surv_joint


@dataclass
class Observation:
    time: float
    event: int
    group: int
    weight: float


def finite(value):
    return value if math.isfinite(value) else None


def mean(values):
    return finite(sum(values) / len(values)) if all(v is not None for v in values) else None


def rank_statistic(scores, edges):
    statistic = 0.0
    degrees = 0
    groups = len(scores)
    for i in range(groups):
        neighbors = list(range(i + 1, groups))
        degree = sum(edges[i][j] for j in neighbors)
        if not degree > 0.0:
            continue
        degrees += 1
        statistic += (scores[i] / degree) * scores[i]
        for j in neighbors:
            share = edges[i][j] / degree
            scores[j] += share * scores[i]
            for k in range(j + 1, groups):
                edges[j][k] += share * edges[i][k]
    return {"chi2": finite(statistic), "df": degrees}


def snapshot(at, group, row, curve, risk, score, stderr):
    return {"time": at, "group": group, "event": row.event, "at_risk": risk,
            "weight": row.weight, "survival": curve.survival, "area": curve.area,
            "stderr": stderr, "rank_score": score}


def observe(part, labels, times, origin, tau):
    part.sort(key=lambda row: (row.time, row.event, row.group))
    size = len(labels)
    positions = {group: i for i, group in enumerate(labels)}
    curves = [Curve(1, 0, 0, origin) for _ in labels]
    history = [[] for _ in labels]
    clock = [[] for _ in labels]
    risks = [0.0] * size
    scores = [0.0] * size
    covariance = [[0.0] * size for _ in labels]
    for row in part:
        risks[positions[row.group]] += row.weight
    state_refs = [ct.byref(state) for state in curves]
    for row in part:
        idx = positions[row.group]
        risk = risks[idx]
        total = sum(risks)
        observed = row.weight if row.event else 0.0
        if observed and total > 1:
            fractions = [value / total for value in risks]
            adjustment = observed * (total - observed) / (total - 1)
            for i, probability in enumerate(fractions):
                scores[i] += (observed if i == idx else 0.0) - observed * probability
                for j, other_probability in enumerate(fractions):
                    covariance[i][j] += joint(adjustment, probability, other_probability, i == j)
        readings = [
            advance(state, row.time, group_risk, observed if i == idx else 0.0)
            for i, (state, group_risk) in enumerate(zip(state_refs, risks))
        ]
        history[idx].append(snapshot(row.time, idx, row, curves[idx], risk, scores[idx], readings[idx]))
        clock[idx].append(row.time)
        risks[idx] -= row.weight

    groups = []
    for i, label in enumerate(labels):
        def lookup(at):
            j = bisect.bisect_right(clock[i], at) - 1
            if j < 0:
                return 1.0, 0.0, max(0.0, at - origin)
            entry = history[i][j]
            area = entry["area"] + max(0.0, at - max(origin, entry["time"])) * entry["survival"]
            return finite(entry["survival"]), finite(entry["stderr"]), finite(area)

        readings = [lookup(at) for at in times]
        surv = [entry[0] for entry in readings]
        groups.append({"group": label, "survival": surv,
                       "log_survival": [math.log(s) if s is not None and s > 0 else None for s in surv],
                       "stderr": [entry[1] for entry in readings], "rmst": lookup(tau)[2]})
    edges = [[-entry for entry in row] for row in covariance]
    return groups, rank_statistic(scores, edges)


def analyze(path, times, origin, tau, shards):
    if NATIVE.surv_limits(0, len(times)):
        return {"ok": False, "error_code": "ERR_QUERY_CAP"}
    if "\x00" in str(path):
        return {"ok": False, "error_code": "ERR_DATA"}
    data = path.read_bytes()
    if not data or len(data) % RECORD.size:
        return {"ok": False, "error_code": "ERR_DATA"}
    observations = []
    labels = set()
    for at, event, group, weight in RECORD.iter_unpack(data):
        if event not in (0, 1) or not math.isfinite(at) or not math.isfinite(weight) or weight <= 0:
            return {"ok": False, "error_code": "ERR_DATA"}
        labels.add(group)
        if NATIVE.surv_limits(len(labels), len(times)):
            return {"ok": False, "error_code": "ERR_QUERY_CAP"}
        observations.append(Observation(tick(at), event, group, weight))
    labels = sorted(labels)
    rows = len(observations)
    shards = min(shards, rows)
    grid = [tick(at) for at in times]
    reports = [observe(observations[rows * i // shards:rows * (i + 1) // shards],
                       labels, grid, tick(origin), tick(tau)) for i in range(shards)]
    groups, logrank = reports[0]
    if shards > 1:
        for i, group in enumerate(groups):
            group["rmst"] = mean([report[0][i]["rmst"] for report in reports])
            for key in ("survival", "log_survival", "stderr"):
                group[key] = [mean([report[0][i][key][j] for report in reports]) for j in range(len(grid))]
        logrank = {"chi2": mean([report[1]["chi2"] for report in reports]),
                   "df": max(report[1]["df"] for report in reports)}
    return {"ok": True, "rows": rows, "times": times, "origin": origin, "tau": tau,
            "groups": groups, "logrank": logrank}
