"""Logits processing pipeline and Mirostat v2 engine.

Pipeline order (per README spec):
  Repetition Penalty (Keskar 2019 / CTRL, sign-aware)
  -> Frequency/Presence Penalty (count-aware, additive)
  -> Temperature (0.0 degenerates to greedy argmax)
  -> Top-k
  -> Top-p / Nucleus (Holtzman 2020, inclusive of first crossing token)
  -> Min-p (Nguyen 2024, threshold relative to peak probability)
  -> stable softmax renormalization + natural-log entropy.

Every truncation step guarantees at least ``min_tokens_to_keep`` candidates;
ties are broken by ascending ``token_id``.
"""
import math
from collections import Counter


def _r6(v):
    x = round(float(v), 6)
    return 0.0 if x == 0.0 else x


def _softmax(pairs):
    """Numerically stable softmax over [(token_id, logit)] preserving order."""
    m = max(v for _, v in pairs)
    exps = [(i, math.exp(v - m)) for i, v in pairs]
    s = sum(e for _, e in exps)
    return [(i, e / s) for i, e in exps]


def _sorted_items(vals):
    """[(token_id, logit)] sorted by (-logit, token_id)."""
    return sorted(enumerate(vals), key=lambda kv: (-kv[1], kv[0]))


def process_logits(
    logits, generated_ids=None, repetition_penalty=1.0, frequency_penalty=0.0,
    presence_penalty=0.0, temperature=1.0, top_k=None, top_p=None, min_p=None,
    min_tokens_to_keep=1,
):
    vals = [float(x) for x in logits]
    mtk = max(1, int(min_tokens_to_keep))
    counts = Counter(generated_ids or [])

    # 1. Repetition penalty (Keskar 2019 / CTRL): divide positive logits by
    #    the penalty but *multiply* negative ones, so penalizing a negative
    #    logit pushes it further down instead of flipping the direction.
    if repetition_penalty != 1.0:
        for tid in counts:
            if 0 <= tid < len(vals):
                v = vals[tid]
                vals[tid] = v / repetition_penalty if v > 0.0 else v * repetition_penalty

    # 2. Frequency/presence penalties: additive, frequency scales with the
    #    occurrence count while presence is a flat per-token offset.
    if frequency_penalty != 0.0 or presence_penalty != 0.0:
        for tid, c in counts.items():
            if 0 <= tid < len(vals):
                vals[tid] -= frequency_penalty * c + presence_penalty

    # 3. Temperature. 0.0 degenerates to greedy decoding: a single argmax
    #    candidate (ties resolved by lowest token_id) with probability 1.
    if temperature == 0.0:
        best = max(range(len(vals)), key=lambda i: (vals[i], -i))
        return {
            "op": "process_logits",
            "candidates": [{"token_id": best, "logit": _r6(vals[best]), "prob": 1.0}],
            "entropy": 0.0,
        }
    if temperature != 1.0:
        vals = [v / temperature for v in vals]

    items = _sorted_items(vals)

    # 4. Top-k truncation (floored by min_tokens_to_keep).
    if top_k is not None:
        items = items[:max(int(top_k), mtk)]

    # 5. Nucleus (top-p) truncation (Holtzman 2020): keep the smallest
    #    prefix whose cumulative probability reaches top_p, *including* the
    #    first token whose addition crosses the threshold.
    if top_p is not None:
        probs = _softmax(items)
        kept = []
        cum = 0.0
        for (tid, lg), (_, p) in zip(items, probs):
            kept.append((tid, lg))
            cum += p
            if cum >= top_p:
                break
        if len(kept) < mtk:
            kept = items[:mtk]
        items = kept

    # 6. Min-p truncation (Nguyen 2024): the cutoff is relative to the peak
    #    probability of the current distribution, p >= min_p * p_max.
    if min_p is not None:
        probs = _softmax(items)
        p_max = max(p for _, p in probs)
        threshold = min_p * p_max
        kept = [kv for kv, (_, p) in zip(items, probs) if p >= threshold]
        if len(kept) < mtk:
            kept = items[:mtk]
        items = kept

    # Final stable softmax renormalization + natural-log entropy.
    probs = _softmax(items)
    lg_map = dict(items)
    cands = sorted(
        [{"token_id": tid, "logit": _r6(lg_map[tid]), "prob": _r6(p)} for tid, p in probs],
        key=lambda d: (-d["prob"], d["token_id"]),
    )
    ent = -sum(p * math.log(p) for _, p in probs if p > 0.0)
    return {"op": "process_logits", "candidates": cands, "entropy": _r6(ent)}


def mirostat_v2(logits, tau, eta, mu=None, chosen_token_id=None):
    """Mirostat v2 (Basu 2021, Algorithm 2).

    Prune tokens whose bit surprisal under the initial distribution exceeds
    ``mu`` (always keeping at least one token), renormalize, then score the
    chosen token's observed surprisal on the truncated distribution and
    update ``mu`` toward the target ``tau`` with learning rate ``eta``.
    """
    mu0 = float(2.0 * tau if mu is None else mu)
    vals = [float(x) for x in logits]
    items = _sorted_items(vals)
    probs = _softmax(items)

    kept = [
        (tid, p)
        for (tid, _), (_, p) in zip(items, probs)
        if -math.log2(p) <= mu0
    ]
    if not kept:  # always keep at least the top token
        kept = [(items[0][0], probs[0][1])]

    total = sum(p for _, p in kept)
    renorm = [(tid, p / total) for tid, p in kept]
    cands = sorted(
        [{"token_id": tid, "prob": _r6(p)} for tid, p in renorm],
        key=lambda d: (-d["prob"], d["token_id"]),
    )

    result = {
        "op": "mirostat_v2",
        "ok": True,
        "error_code": None,
        "mu_before": _r6(mu0),
        "mu_after": None,
        "observed_surprisal": None,
        "candidates": cands,
    }

    if chosen_token_id is not None:
        prob_map = dict(renorm)
        if chosen_token_id not in prob_map:
            result["ok"] = False
            result["error_code"] = "TOKEN_PRUNED"
            return result
        observed = -math.log2(prob_map[chosen_token_id])
        result["observed_surprisal"] = _r6(observed)
        result["mu_after"] = _r6(mu0 - float(eta) * (observed - float(tau)))
    return result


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
