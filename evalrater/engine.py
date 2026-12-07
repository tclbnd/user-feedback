"""Agreement audit: Krippendorff's alpha, Fleiss' kappa and rater quality."""


class EvalRaterError(ValueError):
    """Raised when a case does not satisfy the input contract."""


def _r(x):
    return None if x is None else round(x + 0.0, 6)


def parse_case(payload):
    if not isinstance(payload, dict):
        raise EvalRaterError("case must be an object")
    for key in ("name", "categories", "raters", "items"):
        if key not in payload:
            raise EvalRaterError(f"missing required field: {key}")
    categories = payload["categories"]
    raters = payload["raters"]
    rows = []
    for item in payload["items"]:
        labels = item["labels"]
        if len(labels) != len(raters):
            raise EvalRaterError(f"item {item['id']} must list one value per rater")
        row = []
        for value in labels:
            if value is None:
                row.append(None)
            elif value in categories:
                row.append(categories.index(value))
            else:
                raise EvalRaterError(f"label {value!r} is not a declared category")
        rows.append((item["id"], row))
    ds = {"min_accuracy": 0.6}
    ds.update(payload.get("dawid_skene") or {})
    return {"name": payload["name"], "metric": payload.get("metric", "nominal"), "categories": categories,
            "raters": raters, "items": rows, "ds": ds}


def _delta(metric, categories, a, b):
    if metric == "interval":
        return float(categories[a] - categories[b]) ** 2
    if metric == "ordinal":
        return float(a - b) ** 2
    return 0.0 if a == b else 1.0


def krippendorff_alpha(case):
    metric, cats = case["metric"], case["categories"]
    unit_scores, pooled = [], []
    for _, row in case["items"]:
        values = [v for v in row if v is not None]
        if not values:
            continue
        pooled.extend(values)
        pairs = [(a, b) for i, a in enumerate(values) for j, b in enumerate(values) if i != j]
        unit_scores.append(sum(_delta(metric, cats, a, b) for a, b in pairs) / len(pairs) if pairs else 0.0)
    out = {"metric": metric, "value": None, "status": "ok", "units": len(unit_scores),
           "pairable": len(pooled), "d_o": None, "d_e": None}
    if len(pooled) < 2:
        out["status"] = "no_pairable"
        return out
    d_o = sum(unit_scores) / len(unit_scores)
    total = sum(_delta(metric, cats, a, b) for i, a in enumerate(pooled) for j, b in enumerate(pooled) if i != j)
    d_e = total / (len(pooled) * (len(pooled) - 1))
    out["d_o"], out["d_e"] = _r(d_o), _r(d_e)
    out["value"] = 1.0 if d_e == 0 else _r(1.0 - d_o / d_e)
    return out


def fleiss_kappa(case):
    k = len(case["categories"])
    rows = [[v for v in row if v is not None] for _, row in case["items"]]
    rows = [r for r in rows if r]
    m = sum(len(r) for r in rows) / len(rows)
    totals = [0] * k
    p_sum = 0.0
    for r in rows:
        counts = [0] * k
        for v in r:
            counts[v] += 1
            totals[v] += 1
        p_sum += (sum(c * c for c in counts) - m) / (m * (m - 1))
    p_bar = p_sum / len(rows)
    p_e = sum((t / sum(totals)) ** 2 for t in totals)
    value = 1.0 if p_e == 1 else (p_bar - p_e) / (1.0 - p_e)
    return {"value": _r(value), "status": "ok", "items": len(rows), "raters": int(round(m)),
            "p_bar": _r(p_bar), "p_e": _r(p_e)}


def _majority(row, k):
    counts = [0] * k
    for v in row:
        if v is not None:
            counts[v] += 1
    if not any(counts):
        return None, 0.0
    best = max(range(k), key=lambda j: counts[j])
    return best, counts[best] / sum(counts)


def rater_quality(case):
    k, cats, raters = len(case["categories"]), case["categories"], case["raters"]
    out = {"iterations": 0, "converged": True, "prior": None, "items": [], "raters": [], "changed": []}
    voted = []
    totals = [0] * k
    for iid, row in case["items"]:
        best, share = _majority(row, k)
        voted.append(best)
        if best is None:
            out["items"].append({"id": iid, "label": None, "confidence": None, "majority": None})
            continue
        totals[best] += 1
        out["items"].append({"id": iid, "label": cats[best], "confidence": _r(share), "majority": cats[best]})
    if sum(totals):
        out["prior"] = [_r(t / sum(totals)) for t in totals]
    for w, rid in enumerate(raters):
        seen = [(row[w], voted[i]) for i, (_, row) in enumerate(case["items"]) if row[w] is not None]
        if not seen:
            out["raters"].append({"id": rid, "labels": 0, "accuracy": None, "status": "absent"})
            continue
        acc = sum(1 for a, b in seen if a == b) / len(seen)
        status = "low" if acc < case["ds"]["min_accuracy"] else "ok"
        out["raters"].append({"id": rid, "labels": len(seen), "accuracy": _r(acc), "status": status})
    return out


def evaluate_case(payload):
    case = parse_case(payload)
    return {
        "name": case["name"],
        "valid": True,
        "error": None,
        "alpha": krippendorff_alpha(case),
        "fleiss": fleiss_kappa(case),
        "dawid_skene": rater_quality(case),
    }
