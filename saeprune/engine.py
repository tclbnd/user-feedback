"""稀疏自编码器审计：编码重构与稀疏度统计。"""

import math


class SAEError(ValueError):
    """携带错误码的输入错误。"""


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _vector(raw, code):
    if not isinstance(raw, list) or not all(_finite(v) for v in raw):
        raise SAEError(code)
    return [float(v) for v in raw]


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _parse_sae(raw):
    if not isinstance(raw, dict) or raw.get("arch") != "jumprelu":
        raise SAEError("BAD_SAE")
    w_enc = raw.get("W_enc")
    w_dec = raw.get("W_dec")
    if not isinstance(w_enc, list) or not isinstance(w_dec, list):
        raise SAEError("BAD_SAE")
    sae = {"arch": raw["arch"],
           "b_dec": _vector(raw.get("b_dec"), "BAD_SAE"),
           "W_enc": [_vector(row, "BAD_SAE") for row in w_enc],
           "W_dec": [_vector(row, "BAD_SAE") for row in w_dec],
           "b_enc": _vector(raw.get("b_enc"), "BAD_SAE"),
           "threshold": _vector(raw.get("threshold"), "BAD_SAE")}
    sae["d_in"] = len(sae["b_dec"])
    sae["d_sae"] = len(sae["W_enc"])
    return sae


def encode(sae, x):
    """返回 {特征: 激活值}。"""
    codes = {}
    for i, (row, bias, theta) in enumerate(zip(sae["W_enc"], sae["b_enc"], sae["threshold"])):
        pre = _dot(row, x) + bias
        if pre >= theta:
            codes[i] = pre
    return codes


def decode(sae, codes):
    out = list(sae["b_dec"])
    for i, value in codes.items():
        for d, weight in enumerate(sae["W_dec"][i]):
            out[d] += value * weight
    return out


def evaluate(doc):
    if not isinstance(doc, dict):
        raise SAEError("BAD_FIXTURE")
    sae = _parse_sae(doc.get("sae"))
    raw_inputs = doc.get("inputs")
    if not isinstance(raw_inputs, list) or not raw_inputs:
        raise SAEError("BAD_INPUT")
    inputs = [_vector(x, "BAD_INPUT") for x in raw_inputs]
    n = len(inputs)

    codes, errors = [], []
    for x in inputs:
        active = encode(sae, x)
        recon = decode(sae, active)
        codes.append(active)
        errors.append(sum((a - b) ** 2 for a, b in zip(x, recon)))
    counts = [sum(1 for c in codes if i in c) for i in range(sae["d_sae"])]
    return {
        "arch": sae["arch"], "n_inputs": n, "d_in": sae["d_in"], "d_sae": sae["d_sae"],
        "codes": [[{"feature": i, "value": v} for i, v in sorted(c.items())] for c in codes],
        "mse": sum(errors) / n,
        "fvu": None,
        "l0": sum(len(c) for c in codes) / n,
        "fire_rate": [c / n for c in counts],
        "dead": [],
        "resample": None,
        "absorption": None,
    }
