"""Baseline leave-one-out feature attribution lacking exact Shapley, interactions, and KernelSHAP."""


def _r6(v):
    x = round(float(v), 6)
    return 0.0 if x == 0.0 else x


def exact_shapley(features, coalitions):
    full_key = ",".join(features)
    base_val = float(coalitions.get("", 0.0))
    full_val = float(coalitions.get(full_key, 0.0))
    shaps = {}
    for f in features:
        others = ",".join(x for x in features if x != f)
        shaps[f] = _r6(full_val - float(coalitions.get(others, base_val)))
    res = abs(sum(shaps.values()) - (full_val - base_val))
    return {
        "op": "exact_shapley", "ok": True, "error_code": None,
        "base_value": _r6(base_val), "full_value": _r6(full_val),
        "shapley_values": shaps, "efficiency_residual": _r6(res),
        "dummy_features": [], "symmetric_pairs": [], "interactions": [],
    }


def kernel_shap(features, base_value, full_value, samples):
    delta = float(full_value) - float(base_value)
    per = delta / len(features)
    return {
        "op": "kernel_shap", "ok": True, "error_code": None,
        "shapley_values": {f: _r6(per) for f in features},
        "efficiency_residual": 0.0,
        "used_samples": len(samples),
    }


def run_scenario(operations):
    out = []
    for item in operations:
        if item["op"] == "exact_shapley":
            out.append(exact_shapley(item["features"], item["coalitions"]))
        elif item["op"] == "kernel_shap":
            out.append(kernel_shap(item["features"], item["base_value"], item["full_value"], item["samples"]))
    return out
