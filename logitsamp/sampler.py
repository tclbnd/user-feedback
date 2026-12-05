"""Baseline logits processor with broken penalty sign, top-p cutoff, min-p, and stub mirostat."""
import math


def _r6(v):
    x = round(float(v), 6)
    return 0.0 if x == 0.0 else x


def _softmax(pairs):
    m = max(v for _, v in pairs)
    exps = [(i, math.exp(v - m)) for i, v in pairs]
    s = sum(e for _, e in exps)
    return [(i, e / s) for i, e in exps]


def process_logits(
    logits, generated_ids=None, repetition_penalty=1.0, frequency_penalty=0.0,
    presence_penalty=0.0, temperature=1.0, top_k=None, top_p=None, min_p=None,
    min_tokens_to_keep=1,
):
    vals = [float(x) for x in logits]
    if repetition_penalty != 1.0 and generated_ids:
        for tid in set(generated_ids):
            if 0 <= tid < len(vals):
                vals[tid] = vals[tid] / repetition_penalty
    if temperature > 0:
        vals = [v / temperature for v in vals]
    items = [(i, vals[i]) for i in range(len(vals))]
    items.sort(key=lambda kv: (-kv[1], kv[0]))
    if top_k is not None:
        items = items[:top_k]
    probs = _softmax(items)
    if top_p is not None:
        kept = []
        cum = 0.0
        for (tid, p), (_, lg) in zip(probs, items):
            if cum + p < top_p:
                kept.append((tid, lg))
                cum += p
        if kept:
            items = kept
            probs = _softmax(items)
    if min_p is not None:
        kept = [(tid, lg) for (tid, p), (_, lg) in zip(probs, items) if p >= min_p]
        if kept:
            items = kept
            probs = _softmax(items)
    lg_map = dict(items)
    cands = sorted(
        [{"token_id": tid, "logit": _r6(lg_map[tid]), "prob": _r6(p)} for tid, p in probs],
        key=lambda d: (-d["prob"], d["token_id"]),
    )
    ent = -sum(p * math.log(p) for _, p in probs if p > 0)
    return {"op": "process_logits", "candidates": cands, "entropy": _r6(ent)}


def mirostat_v2(logits, tau, eta, mu=None, chosen_token_id=None):
    m0 = float(2.0 * tau if mu is None else mu)
    return {
        "op": "mirostat_v2", "ok": False, "error_code": "TOKEN_PRUNED",
        "mu_before": _r6(m0), "mu_after": None, "observed_surprisal": None, "candidates": [],
    }


def run_scenario(operations):
    out = []
    for item in operations:
        if item["op"] == "process_logits":
            out.append(process_logits(
                item["logits"],
                generated_ids=item.get("generated_ids"),
                repetition_penalty=item.get("repetition_penalty", 1.0),
                frequency_penalty=item.get("frequency_penalty", 0.0),
                presence_penalty=item.get("presence_penalty", 0.0),
                temperature=item.get("temperature", 1.0),
                top_k=item.get("top_k"),
                top_p=item.get("top_p"),
                min_p=item.get("min_p"),
                min_tokens_to_keep=item.get("min_tokens_to_keep", 1),
            ))
        elif item["op"] == "mirostat_v2":
            out.append(mirostat_v2(
                item["logits"], item["tau"], item["eta"],
                mu=item.get("mu"), chosen_token_id=item.get("chosen_token_id"),
            ))
    return out
