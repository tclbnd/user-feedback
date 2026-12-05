"""Minimal baseline speculative decoding simulator."""

import math


def _softmax(logits, temperature=1.0):
    exps = [math.exp(x / temperature) for x in logits]
    s = sum(exps)
    return [e / s for e in exps]


def _sample_cdf(probs, u):
    acc = 0.0
    for idx, p in enumerate(probs):
        acc += p
        if acc >= u:
            return idx
    return len(probs) - 1


def simulate_speculative(config, steps):
    temp = config.get("temperature", 1.0)
    cur_k = config["init_k"]
    emitted_all = []
    step_logs = []
    total_drafted = 0
    total_accepted = 0
    total_rollback = 0

    for idx, st in enumerate(steps):
        d_toks = st["draft_tokens"]
        k = len(d_toks)
        total_drafted += k
        accepted = 0
        step_emitted = []
        bonus = False
        for i in range(k):
            p = _softmax(st["target_logits"][i], temp if temp > 0 else 1.0)
            q = _softmax(st["draft_logits"][i], temp if temp > 0 else 1.0)
            tok = d_toks[i]
            alpha = min(1.0, p[tok] / q[tok])
            if st["u_accept"][i] < alpha:
                step_emitted.append(tok)
                accepted += 1
            else:
                corr = _sample_cdf(p, st["u_sample"])
                step_emitted.append(corr)
                break
        else:
            p_bonus = _softmax(st["target_logits"][k], temp if temp > 0 else 1.0)
            step_emitted.append(_sample_cdf(p_bonus, st["u_sample"]))
            bonus = True

        emitted_all.extend(step_emitted)
        total_accepted += accepted
        rb = k - accepted
        total_rollback += rb
        rate = accepted / k
        step_logs.append({
            "step": idx,
            "effective_k": k,
            "accepted_draft": accepted,
            "emitted": step_emitted,
            "bonus_emitted": bonus,
            "kv_rollback": rb,
            "hit_eos": False,
            "step_acceptance_rate": round(rate, 6),
            "next_k": cur_k,
        })

    mean_tps = len(emitted_all) / len(step_logs) if step_logs else 0.0
    return {
        "op": "simulate",
        "stopped_reason": "STEPS_EXHAUSTED",
        "emitted_tokens": emitted_all,
        "total_emitted": len(emitted_all),
        "total_drafted": total_drafted,
        "total_accepted_draft": total_accepted,
        "total_kv_rollback": total_rollback,
        "final_k": cur_k,
        "final_ema_acceptance": round(total_accepted / total_drafted, 6) if total_drafted else 0.0,
        "mean_tokens_per_step": round(mean_tps, 6),
        "steps": step_logs,
    }


def run_operations(operations):
    return [simulate_speculative(item["config"], item["steps"]) for item in operations]
