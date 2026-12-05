"""Speculative decoding verification engine.

Implements the modified rejection-sampling scheme of Leviathan et al. 2023
("Fast Inference from Transformers via Speculative Decoding") with:

* numerically stable (max-shifted) softmax construction,
* optional temperature / top_k / top_p truncation with re-normalisation,
* greedy (temperature == 0) verification,
* residual distribution ``norm(max(0, p - q))`` rejection sampling,
* a zero-probability draft guard (``q(x) == 0`` can never be accepted),
* an EOS / ``max_new_tokens`` aware state machine that stops mid-step,
* KV-rollback accounting and an EMA-driven adaptive draft window.
"""

import math

# exp(-745) is the smallest strictly positive double we care to represent;
# anything below it safely underflows to 0 without changing the result.
_EXP_FLOOR = -745.0


def _argmax_token(logits):
    """Smallest token id holding the largest logit (ties -> lowest id)."""
    best = 0
    for i in range(1, len(logits)):
        if logits[i] > logits[best]:
            best = i
    return best


def _stable_softmax(logits, temperature):
    """Max-shifted softmax so huge logits cannot overflow ``exp``."""
    n = len(logits)
    if n == 0:
        return []
    m = max(logits)
    weights = [0.0] * n
    for i in range(n):
        # ``x - m <= 0`` keeps the exponent bounded; -inf underflows to 0.
        z = (logits[i] - m) / temperature
        if z >= _EXP_FLOOR:
            weights[i] = math.exp(z)
    total = math.fsum(weights)
    if total <= 0.0:  # defensive: every term underflowed
        weights[_argmax_token(logits)] = 1.0
        total = 1.0
    return [w / total for w in weights]


def _apply_truncation(probs, top_k, top_p):
    """Keep the top-k / nucleus (top-p) support and re-normalise it.

    Ordering is by descending probability, ties broken by ascending token id.
    Without any truncation the distribution is returned unchanged.
    """
    n = len(probs)
    if n == 0:
        return []
    if top_k is None and top_p is None:
        return list(probs)

    order = sorted(range(n), key=lambda i: (-probs[i], i))
    keep = [False] * n
    limit = n if top_k is None else min(max(top_k, 0), n)
    for i in order[:limit]:
        keep[i] = True

    if top_p is not None:
        cumulative = 0.0
        nucleus = []
        for i in order:
            if not keep[i]:
                continue
            nucleus.append(i)
            cumulative += probs[i]
            if cumulative >= top_p:
                break
        keep = [False] * n
        for i in nucleus:
            keep[i] = True

    total = math.fsum(probs[i] for i in range(n) if keep[i])
    if total <= 0.0:  # defensive: keep the single most likely token
        fallback = [0.0] * n
        fallback[order[0]] = 1.0
        return fallback
    return [probs[i] / total if keep[i] else 0.0 for i in range(n)]


def _build_distribution(logits, temperature, top_k, top_p):
    """Turn logits into a sampling distribution honouring the decode mode."""
    if temperature <= 0.0:
        # Greedy mode: one-hot at the argmax (ties -> smallest token id).
        probs = [0.0] * len(logits)
        if probs:
            probs[_argmax_token(logits)] = 1.0
        return probs
    return _apply_truncation(_stable_softmax(logits, temperature), top_k, top_p)


def _sample_inverse_cdf(probs, u):
    """First index whose cumulative probability is strictly greater than ``u``."""
    acc = 0.0
    last_positive = -1
    for i, p in enumerate(probs):
        if p <= 0.0:
            continue
        last_positive = i
        acc += p
        if acc > u:
            return i
    return last_positive if last_positive >= 0 else 0


def _residual_distribution(p, q):
    """``norm(max(0, p - q))`` with a safe fallback to the target ``p``."""
    residual = [pi - qi if pi > qi else 0.0 for pi, qi in zip(p, q)]
    total = math.fsum(residual)
    if total > 0.0:
        return [r / total for r in residual]
    # Residual is numerically empty (p == q): fall back to the target law.
    total_p = math.fsum(p)
    if total_p > 0.0:
        return [pi / total_p for pi in p]
    n = len(p)
    return [1.0 / n] * n if n else []


def _acceptance_ratio(p, q, token):
    """``min(1, p(x)/q(x))``; ``q(x) == 0`` is rejected instead of dividing."""
    if token < 0 or token >= len(p) or token >= len(q):
        return 0.0
    q_prob = q[token]
    if q_prob <= 0.0:
        return 0.0
    p_prob = p[token]
    if p_prob <= 0.0:
        return 0.0
    return min(1.0, p_prob / q_prob)


def _grow_window(cur_k, config):
    return min(config["max_k"], cur_k + config["grow_step"])


def _shrink_window(cur_k, config):
    return max(config["min_k"], cur_k - config["shrink_step"])


def simulate_speculative(config, steps):
    """Run the full verification / stop / adaptive-window state machine."""
    temperature = config["temperature"]
    top_k = config.get("top_k")
    top_p = config.get("top_p")
    eos_token_id = config.get("eos_token_id")
    max_new_tokens = config["max_new_tokens"]
    low_threshold = config["low_threshold"]
    ema_alpha = config["ema_alpha"]

    cur_k = config["init_k"]
    ema = None

    emitted_all = []
    step_logs = []
    total_drafted = 0
    total_accepted = 0
    total_rollback = 0
    stopped_reason = "STEPS_EXHAUSTED"

    for step_index, step in enumerate(steps):
        draft_tokens = step["draft_tokens"]
        k = len(draft_tokens)
        total_drafted += k

        verified = 0
        accepted = 0
        rejected = False
        hit_eos = False
        budget_hit = False
        bonus_emitted = False
        step_emitted = []

        for i in range(k):
            target_logits = step["target_logits"][i]
            draft_logits = step["draft_logits"][i]
            p = _build_distribution(target_logits, temperature, top_k, top_p)
            q = _build_distribution(draft_logits, temperature, top_k, top_p)

            token = draft_tokens[i]
            verified += 1

            if step["u_accept"][i] < _acceptance_ratio(p, q, token):
                accepted += 1
                emitted_token = token
            else:
                rejected = True
                emitted_token = _sample_inverse_cdf(
                    _residual_distribution(p, q), step["u_sample"]
                )

            step_emitted.append(emitted_token)
            emitted_all.append(emitted_token)

            if eos_token_id is not None and emitted_token == eos_token_id:
                hit_eos = True
            if len(emitted_all) >= max_new_tokens:
                budget_hit = True

            if hit_eos or budget_hit:
                break
            if rejected:  # rejection ends the draft phase for this step
                break

        full_acceptance = (not rejected) and verified == k

        if full_acceptance and not hit_eos and not budget_hit:
            # Every draft slot survived -> sample a bonus token from p_{K}.
            bonus_probs = _build_distribution(
                step["target_logits"][k], temperature, top_k, top_p
            )
            bonus_token = _sample_inverse_cdf(bonus_probs, step["u_sample"])
            step_emitted.append(bonus_token)
            emitted_all.append(bonus_token)
            bonus_emitted = True
            if eos_token_id is not None and bonus_token == eos_token_id:
                hit_eos = True
            if len(emitted_all) >= max_new_tokens:
                budget_hit = True

        rollback = k - accepted
        rate = (accepted / verified) if verified else 0.0

        if full_acceptance:
            next_k = _grow_window(cur_k, config)
        elif rate < low_threshold:
            next_k = _shrink_window(cur_k, config)
        else:
            next_k = cur_k

        if ema is None:
            ema = rate
        else:
            ema = ema_alpha * rate + (1.0 - ema_alpha) * ema

        step_logs.append({
            "step": step_index,
            "effective_k": verified,
            "accepted_draft": accepted,
            "emitted": step_emitted,
            "bonus_emitted": bonus_emitted,
            "kv_rollback": rollback,
            "hit_eos": hit_eos,
            "step_acceptance_rate": round(rate, 6),
            "next_k": next_k,
        })

        total_accepted += accepted
        total_rollback += rollback
        cur_k = next_k

        if hit_eos:
            stopped_reason = "EOS"
            break
        if budget_hit:
            stopped_reason = "MAX_TOKENS"
            break
    else:
        stopped_reason = "STEPS_EXHAUSTED"

    mean_tokens_per_step = (
        len(emitted_all) / len(step_logs) if step_logs else 0.0
    )

    return {
        "op": "simulate",
        "stopped_reason": stopped_reason,
        "emitted_tokens": emitted_all,
        "total_emitted": len(emitted_all),
        "total_drafted": total_drafted,
        "total_accepted_draft": total_accepted,
        "total_kv_rollback": total_rollback,
        "final_k": cur_k,
        "final_ema_acceptance": round(ema if ema is not None else 0.0, 6),
        "mean_tokens_per_step": round(mean_tokens_per_step, 6),
        "steps": step_logs,
    }


def run_operations(operations):
    return [simulate_speculative(item["config"], item["steps"]) for item in operations]
