"""Offline replay and reconciliation for expbucket snapshots.

The module reconstructs per-user bucket assignments from the publish-time
experiment configuration and user snapshot, then reconciles the post-pause
metric snapshot with Pearson SRM goodness-of-fit tests and relative
guardrail evaluations.

The hash protocol (see README) is UTF-8 ``salt:user`` -> SHA-256 -> the
first eight bytes as an unsigned big-endian 64-bit prefix -> modulo the
bucket count.  Domain selection uses the top-level salt; every layer uses
its own salt.  All ordering and rounding is explicit and deterministic so
the same snapshot reproduces the same report on any machine.
"""
import hashlib
import math


class CaseError(ValueError):
    """Raised when the input file cannot be used."""


DEFAULT_BUCKETS = 1000
DEFAULT_SRM_ALPHA = 0.0005

STATUS_NO_DATA = "NO_DATA"
STATUS_SRM = "SRM"
STATUS_HALTED = "HALTED"
STATUS_OK = "OK"

# The README lists the statuses in priority order; the first applicable
# status wins (NO_DATA outranks SRM, which outranks a guardrail halt).
STATUS_PRIORITY = (STATUS_NO_DATA, STATUS_SRM, STATUS_HALTED, STATUS_OK)

BETTER_LOWER = "lower"
BETTER_HIGHER = "higher"


def _is_nonneg_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_finite_number(value):
    return (isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value))


def hash_slot(salt, user, buckets):
    """Return the deterministic bucket slot for ``salt:user``."""
    digest = hashlib.sha256(f"{salt}:{user}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % buckets


def _check_interval(value, buckets, label):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise CaseError(f"{label} range must be a [lo, hi] pair")
    lo, hi = value
    if not (isinstance(lo, int) and not isinstance(lo, bool)
            and isinstance(hi, int) and not isinstance(hi, bool)):
        raise CaseError(f"{label} range bounds must be integers")
    if lo < 0 or hi > buckets or lo >= hi:
        raise CaseError(
            f"{label} range {[lo, hi]} must be a non-empty half-open "
            f"interval within [0, {buckets})")
    return lo, hi


def _assert_disjoint(intervals, label):
    """Reject overlapping half-open intervals.

    ``intervals`` is an iterable of ``(lo, hi, name)``.  Adjacent intervals
    such as ``[0, 450)`` and ``[450, 900)`` are disjoint and allowed.
    """
    ordered = sorted((lo, hi, name) for lo, hi, name in intervals)
    for (lo_a, hi_a, name_a), (lo_b, hi_b, name_b) in zip(ordered, ordered[1:]):
        if lo_b < hi_a:
            raise CaseError(
                f"{label} ranges overlap: {name_a} [{lo_a}, {hi_a}) and "
                f"{name_b} [{lo_b}, {hi_b})")


def _parse_guardrails(raw, eid):
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise CaseError(f"experiment {eid!r} guardrails must be an array")
    guardrails = []
    seen_metrics = set()
    for item in raw:
        if not isinstance(item, dict):
            raise CaseError(f"experiment {eid!r} guardrail entries must be objects")
        metric = item.get("metric")
        if not isinstance(metric, str) or not metric:
            raise CaseError(f"experiment {eid!r} guardrail metric is required")
        if metric in seen_metrics:
            raise CaseError(
                f"experiment {eid!r} has duplicate guardrail metric {metric!r}")
        seen_metrics.add(metric)
        max_degradation = item.get("max_degradation")
        if not _is_finite_number(max_degradation) or max_degradation < 0:
            raise CaseError(
                f"guardrail {eid!r}:{metric!r} max_degradation must be a "
                f"non-negative number")
        better = item.get("better", BETTER_LOWER)
        if better not in (BETTER_LOWER, BETTER_HIGHER):
            raise CaseError(
                f"guardrail {eid!r}:{metric!r} better must be 'lower' or 'higher'")
        guardrails.append({
            "metric": metric,
            "max_degradation": float(max_degradation),
            "better": better,
        })
    return guardrails


def _parse_case(doc):
    """Validate the raw document and return a normalized working copy."""
    if not isinstance(doc, dict):
        raise CaseError("case must be a JSON object")

    name = doc.get("name")
    if not isinstance(name, str) or not name:
        raise CaseError("name is required and must be a non-empty string")

    salt = doc.get("salt")
    if not isinstance(salt, str):
        raise CaseError("salt is required and must be a string")

    buckets = doc.get("buckets", DEFAULT_BUCKETS)
    if not isinstance(buckets, int) or isinstance(buckets, bool) or buckets <= 0:
        raise CaseError("buckets must be a positive integer")

    alpha = doc.get("srm_alpha", DEFAULT_SRM_ALPHA)
    if not _is_finite_number(alpha) or not (0.0 <= float(alpha) <= 1.0):
        raise CaseError("srm_alpha must be a number between 0 and 1")
    alpha = float(alpha)

    raw_domains = doc.get("domains")
    if not isinstance(raw_domains, list) or not raw_domains:
        raise CaseError("domains must be a non-empty array")

    domains = []
    domain_ids = set()
    domain_intervals = []
    experiments_by_id = {}
    arms_by_experiment = {}

    for raw_domain in raw_domains:
        if not isinstance(raw_domain, dict):
            raise CaseError("each domain must be an object")
        did = raw_domain.get("id")
        if not isinstance(did, str) or not did:
            raise CaseError("domain id is required and must be a non-empty string")
        if did in domain_ids:
            raise CaseError(f"duplicate domain id {did!r}")
        domain_ids.add(did)

        dlo, dhi = _check_interval(raw_domain.get("range"), buckets,
                                   f"domain {did!r}")
        domain_intervals.append((dlo, dhi, did))

        raw_layers = raw_domain.get("layers")
        if not isinstance(raw_layers, list):
            raise CaseError(f"domain {did!r} layers must be an array")

        layers = []
        layer_ids = set()
        for raw_layer in raw_layers:
            if not isinstance(raw_layer, dict):
                raise CaseError(f"domain {did!r} layers must be objects")
            lid = raw_layer.get("id")
            if not isinstance(lid, str) or not lid:
                raise CaseError(f"domain {did!r} contains a layer without id")
            if lid in layer_ids:
                raise CaseError(f"duplicate layer id {lid!r} in domain {did!r}")
            layer_ids.add(lid)

            layer_salt = raw_layer.get("salt")
            if not isinstance(layer_salt, str):
                raise CaseError(f"layer {lid!r} salt is required and must be a string")

            raw_experiments = raw_layer.get("experiments")
            if not isinstance(raw_experiments, list):
                raise CaseError(f"layer {lid!r} experiments must be an array")

            experiments = []
            layer_intervals = []
            for raw_exp in raw_experiments:
                if not isinstance(raw_exp, dict):
                    raise CaseError(f"layer {lid!r} experiments must be objects")
                eid = raw_exp.get("id")
                if not isinstance(eid, str) or not eid:
                    raise CaseError(f"layer {lid!r} contains an experiment without id")
                if eid in experiments_by_id:
                    raise CaseError(f"duplicate experiment id {eid!r}")

                control = raw_exp.get("control")
                if not isinstance(control, str) or not control:
                    raise CaseError(f"experiment {eid!r} control is required")

                raw_arms = raw_exp.get("arms")
                if not isinstance(raw_arms, list) or not raw_arms:
                    raise CaseError(f"experiment {eid!r} arms must be a non-empty array")

                arms = []
                arm_names = set()
                for raw_arm in raw_arms:
                    if not isinstance(raw_arm, dict):
                        raise CaseError(f"experiment {eid!r} arms must be objects")
                    aname = raw_arm.get("name")
                    if not isinstance(aname, str) or not aname:
                        raise CaseError(f"experiment {eid!r} contains an arm without name")
                    if aname in arm_names:
                        raise CaseError(
                            f"experiment {eid!r} has duplicate arm name {aname!r}")
                    arm_names.add(aname)
                    alo, ahi = _check_interval(raw_arm.get("range"), buckets,
                                               f"arm {eid}:{aname!r}")
                    arms.append({"name": aname, "range": [alo, ahi],
                                 "lo": alo, "hi": ahi})
                    layer_intervals.append((alo, ahi, f"{eid}:{aname}"))

                if control not in arm_names:
                    raise CaseError(
                        f"experiment {eid!r} control {control!r} does not match "
                        f"any arm name")

                guardrails = _parse_guardrails(raw_exp.get("guardrails"), eid)
                exp = {"id": eid, "layer": lid, "control": control,
                       "arms": arms, "guardrails": guardrails}
                experiments.append(exp)
                experiments_by_id[eid] = exp
                arms_by_experiment[eid] = {arm["name"]: arm for arm in arms}

            # Every group interval inside one layer is mutually exclusive,
            # including arms of different experiments sharing the layer.
            _assert_disjoint(layer_intervals, f"layer {lid!r} group")
            layers.append({"id": lid, "salt": layer_salt,
                           "experiments": experiments})

        domains.append({"id": did, "range": [dlo, dhi],
                       "lo": dlo, "hi": dhi, "layers": layers})

    _assert_disjoint(domain_intervals, "domain")

    raw_users = doc.get("users")
    if not isinstance(raw_users, list):
        raise CaseError("users must be an array of unique strings")
    users = []
    seen_users = set()
    for user in raw_users:
        if not isinstance(user, str):
            raise CaseError("users must be strings")
        if user in seen_users:
            raise CaseError(f"duplicate user {user!r} in users snapshot")
        seen_users.add(user)
        users.append(user)

    observations = _parse_observations(doc.get("observations", []),
                                       experiments_by_id, arms_by_experiment)

    return {"name": name, "salt": salt, "buckets": buckets, "alpha": alpha,
            "domains": domains, "users": users, "observations": observations,
            "experiments": experiments_by_id}


def _parse_observations(raw, experiments_by_id, arms_by_experiment):
    if not isinstance(raw, list):
        raise CaseError("observations must be an array")
    observations = {}
    for item in raw:
        if not isinstance(item, dict):
            raise CaseError("each observation must be an object")
        eid = item.get("experiment")
        if not isinstance(eid, str) or eid not in experiments_by_id:
            raise CaseError(
                f"observation references unknown experiment {eid!r}")
        if eid in observations:
            raise CaseError(f"more than one observation for experiment {eid!r}")

        raw_arms = item.get("arms")
        if not isinstance(raw_arms, dict) or not raw_arms:
            raise CaseError(f"observation for {eid!r} must map arm names to snapshots")

        arms = {}
        for aname, arm_snapshot in raw_arms.items():
            if not isinstance(aname, str):
                raise CaseError(f"observation for {eid!r} has non-string arm name")
            if aname not in arms_by_experiment[eid]:
                raise CaseError(
                    f"observation for {eid!r} references unknown arm {aname!r}")
            if not isinstance(arm_snapshot, dict):
                raise CaseError(
                    f"observation arm {eid!r}:{aname!r} must be an object")
            user_count = arm_snapshot.get("users")
            if not _is_nonneg_int(user_count):
                raise CaseError(
                    f"observation {eid!r}:{aname!r} users must be a non-negative integer")

            raw_metrics = arm_snapshot.get("metrics", {})
            if not isinstance(raw_metrics, dict):
                raise CaseError(
                    f"observation {eid!r}:{aname!r} metrics must be an object")
            metrics = {}
            for metric, value in raw_metrics.items():
                if not isinstance(metric, str) or not metric:
                    raise CaseError(
                        f"observation {eid!r}:{aname!r} has a metric without name")
                if not _is_nonneg_int(value):
                    raise CaseError(
                        f"observation {eid!r}:{aname!r} metric {metric!r} "
                        f"event count must be a non-negative integer")
                metrics[metric] = value
            arms[aname] = {"users": user_count, "metrics": metrics}

        observations[eid] = {"arms": arms}
    return observations


def assign_user(user, domain, buckets):
    """Replay one user inside one domain.

    Each layer is hashed with that layer's own salt; all experiments in the
    layer are considered.  Because group ranges within a layer are mutually
    exclusive, at most one arm matches per layer.
    """
    row = {"user": user, "domain": domain["id"], "arms": []}
    for layer in sorted(domain["layers"], key=lambda item: item["id"]):
        slot = hash_slot(layer["salt"], user, buckets)
        for exp in layer["experiments"]:
            for arm in exp["arms"]:
                lo, hi = arm["range"]
                if lo <= slot < hi:
                    row["arms"].append({
                        "layer": layer["id"],
                        "experiment": exp["id"],
                        "arm": arm["name"],
                    })
                    break
            else:
                continue
            break
    row["arms"].sort(key=lambda item: item["layer"])
    return row


def _chi2_survival(df, chi2):
    """Upper-tail probability of a chi-square distribution.

    Computed from the regularized upper incomplete gamma
    ``Q(df/2, chi2/2)`` using Numerical Recipes' series / continued
    fraction, so no third-party statistics library is required.
    """
    if chi2 <= 0.0:
        return 1.0
    a = df / 2.0
    x = chi2 / 2.0
    log_gamma_a = math.lgamma(a)

    if x < a + 1.0:
        # Regularized lower incomplete gamma P(a, x) via power series.
        ap = a
        delta = 1.0 / a
        series_sum = delta
        for _ in range(10000):
            ap += 1.0
            delta *= x / ap
            series_sum += delta
            if abs(delta) <= abs(series_sum) * 1e-15:
                break
        lower = series_sum * math.exp(-x + a * math.log(x) - log_gamma_a)
        survival = 1.0 - lower
    else:
        # Regularized upper incomplete gamma Q(a, x) via continued fraction.
        b = x + 1.0 - a
        tiny = 1e-300
        c = 1e300
        d = 1.0 / b
        fraction = d
        for i in range(1, 10000):
            an = -i * (i - a)
            b += 2.0
            d = an * d + b
            if abs(d) < tiny:
                d = tiny
            c = b + an / c
            if abs(c) < tiny:
                c = tiny
            d = 1.0 / d
            delta = d * c
            fraction *= delta
            if abs(delta - 1.0) < 1e-15:
                break
        survival = math.exp(-x + a * math.log(x) - log_gamma_a) * fraction

    if survival < 0.0:
        return 0.0
    if survival > 1.0:
        return 1.0
    return survival


def _srm_result(exp, counts, total_users, alpha):
    """Pearson goodness-of-fit against the range-derived allocation ratios."""
    widths = [arm["range"][1] - arm["range"][0] for arm in exp["arms"]]
    width_total = sum(widths)
    expected = [total_users * width / width_total for width in widths]
    chi2 = sum((observed - expected_count) ** 2 / expected_count
               for observed, expected_count in zip(counts, expected))
    df = len(exp["arms"]) - 1
    p_value = _chi2_survival(df, chi2)
    return {
        "users": total_users,
        "df": df,
        "chi2": round(chi2, 4),
        "p_value": round(p_value, 6),
        "mismatch": bool(p_value < alpha),
    }


def _rate(events, users):
    if users > 0:
        return events / users
    if events == 0:
        return 0.0
    return math.inf


def _relative_degradation(better, control_rate, arm_rate):
    """Relative degradation versus the control rate (positive means worse)."""
    if better == BETTER_HIGHER:
        # Higher-is-better guardrails degrade when the arm has fewer good
        # events than control.
        if control_rate == 0.0:
            return 0.0
        return (control_rate - arm_rate) / control_rate
    # Lower-is-better guardrails degrade when the arm has more bad events.
    if control_rate == 0.0:
        return math.inf if arm_rate > 0.0 else 0.0
    return (arm_rate - control_rate) / control_rate


def _guardrail_rows(exp, arm_snapshots):
    control_name = exp["control"]
    control_snapshot = arm_snapshots.get(control_name)
    control_users = control_snapshot["users"] if control_snapshot else 0

    rows = []
    for guardrail in exp["guardrails"]:
        metric = guardrail["metric"]
        better = guardrail["better"]
        max_degradation = guardrail["max_degradation"]

        control_events = 0
        if control_snapshot is not None:
            control_events = control_snapshot["metrics"].get(metric, 0)
        control_rate = _rate(control_events, control_users)

        for arm in exp["arms"]:
            arm_name = arm["name"]
            if arm_name == control_name:
                continue
            snapshot = arm_snapshots.get(arm_name)
            arm_users = snapshot["users"] if snapshot else 0
            arm_events = snapshot["metrics"].get(metric, 0) if snapshot else 0
            arm_rate = _rate(arm_events, arm_users)
            degradation = _relative_degradation(
                better, control_rate, arm_rate)
            rows.append({
                "metric": metric,
                "arm": arm_name,
                "control_rate": round(control_rate, 6),
                "arm_rate": round(arm_rate, 6),
                "degradation": round(degradation, 6),
                "tripped": bool(degradation > max_degradation),
            })

    rows.sort(key=lambda row: (row["metric"], row["arm"]))
    return rows


def _evaluate_experiment(exp, observation, alpha):
    result = {"id": exp["id"], "layer": exp["layer"],
              "status": STATUS_NO_DATA, "srm": None, "guardrails": []}

    if observation is None:
        return result

    arm_snapshots = observation["arms"]
    counts = [arm_snapshots.get(arm["name"], {"users": 0})["users"]
              for arm in exp["arms"]]
    total_users = sum(counts)
    if total_users <= 0:
        # The observation exists but carries no enrolled users: there is no
        # metric evidence to test or guard.
        return result

    srm = _srm_result(exp, counts, total_users, alpha)
    guardrails = _guardrail_rows(exp, arm_snapshots)
    tripped = any(row["tripped"] for row in guardrails)

    if srm["mismatch"]:
        status = STATUS_SRM
    elif tripped:
        status = STATUS_HALTED
    else:
        status = STATUS_OK

    result.update({"status": status, "srm": srm, "guardrails": guardrails})
    return result


def evaluate_case(doc):
    """Replay one snapshot document and return the reviewer report body."""
    case = _parse_case(doc)
    buckets = case["buckets"]
    salt = case["salt"]

    assignments = []
    for user in sorted(case["users"]):
        top_slot = hash_slot(salt, user, buckets)
        domain = next((domain for domain in case["domains"]
                       if domain["lo"] <= top_slot < domain["hi"]), None)
        if domain is None:
            # The user's top-salt slot falls outside every recorded domain
            # interval; keep the user visible with an empty arm list so the
            # snapshot reconciles one-to-one with the input users.
            assignments.append({"user": user, "domain": None, "arms": []})
        else:
            assignments.append(assign_user(user, domain, buckets))

    experiments = [
        _evaluate_experiment(case["experiments"][eid],
                             case["observations"].get(eid),
                             case["alpha"])
        for eid in sorted(case["experiments"])
    ]

    return {"name": case["name"], "valid": True, "error": None,
            "assignments": assignments, "experiments": experiments}


def experiment_rows(domains):
    """Backwards-compatible helper: base experiment rows sorted by id."""
    rows = []
    for domain in domains:
        for layer in domain["layers"]:
            for exp in layer["experiments"]:
                rows.append({"id": exp["id"], "layer": layer["id"],
                             "status": STATUS_NO_DATA,
                             "srm": None, "guardrails": []})
    return sorted(rows, key=lambda row: row["id"])
