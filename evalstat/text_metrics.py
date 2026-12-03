"""Basic text matching and Pass@k estimators."""


class EvalStatError(ValueError):
    """Raised when evaluation inputs violate schema or domain rules."""


def normalize_answer(text):
    return str(text).strip().lower()


def evaluate_text_match(op):
    samples = op.get("samples", [])
    per_sample = []
    em_cnt = 0
    nm_cnt = 0
    for idx, item in enumerate(samples):
        sid = item.get("id", f"s{idx}")
        pred = item["prediction"]
        refs = item["references"]
        first_ref = refs[0]
        em = pred == first_ref
        norm_pred = normalize_answer(pred)
        nm = norm_pred == normalize_answer(first_ref)
        if em:
            em_cnt += 1
        if nm:
            nm_cnt += 1
        per_sample.append({
            "id": sid,
            "exact_match": em,
            "normalized_match": nm,
            "normalized_prediction": norm_pred,
        })
    n = len(samples)
    return {
        "op": "text_match",
        "sample_count": n,
        "exact_match_count": em_cnt,
        "normalized_match_count": nm_cnt,
        "exact_match": round(em_cnt / n, 6),
        "normalized_match": round(nm_cnt / n, 6),
        "per_sample": per_sample,
    }


def compute_pass_at_k(n, c, k):
    fail_rate = (n - c) / n
    return 1.0 - (fail_rate ** k)


def evaluate_pass_at_k(op):
    k_values = sorted(op["k_values"])
    problems = op["problems"]
    per_problem = []
    totals = {k: 0.0 for k in k_values}
    for idx, prob in enumerate(problems):
        pid = prob.get("id", f"p{idx}")
        n, c = prob["n"], prob["c"]
        scores = {}
        for k in k_values:
            val = compute_pass_at_k(n, c, k)
            totals[k] += val
            scores[str(k)] = round(val, 6)
        per_problem.append({"id": pid, "n": n, "c": c, "scores": scores})
    m = len(problems)
    return {
        "op": "pass_at_k",
        "problem_count": m,
        "pass_at_k": {str(k): round(totals[k] / m, 6) for k in k_values},
        "per_problem": per_problem,
    }
