"""Group-relative advantages and clipped policy loss audit."""
import math
import statistics

DEFAULTS = {
    "advantage": "grpo",
    "eps": 1e-6,
    "clip_low": 0.2,
    "clip_high": 0.2,
    "kl_coef": 0.04,
    "reduction": "seq_mean",
    "ratio_alarm": 10.0,
    "process_weight": 0.5,
}


class GrpoEvalError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def load_config(doc):
    if not isinstance(doc, dict) or not isinstance(doc.get("groups"), list):
        raise GrpoEvalError("INVALID_FIXTURE")
    cfg = dict(DEFAULTS)
    cfg.update(doc.get("config") or {})
    return cfg


def group_advantages(rewards, cfg):
    mean = statistics.fmean(rewards)
    std = statistics.stdev(rewards)
    scale = math.sqrt(std * std + cfg["eps"])
    return mean, std, [(r - mean) / scale for r in rewards]


def rollout_terms(rollout, adv, cfg):
    eps = cfg["clip_low"]
    objs, kls, olds = [], [], []
    clipped = outliers = 0
    for new, old, ref, keep in zip(rollout["logp_new"], rollout["logp_old"],
                                   rollout["logp_ref"], rollout["action_mask"]):
        ratio = math.exp(new - old)
        surr1 = ratio * adv
        surr2 = min(max(ratio, 1 - eps), 1 + eps) * adv
        if keep:
            objs.append(min(surr1, surr2))
            kls.append(new - ref)
            olds.append(new - old)
            clipped += ratio < 1 - eps or ratio > 1 + eps
            outliers += ratio > cfg["ratio_alarm"]
    return objs, kls, olds, clipped, outliers


def evaluate(doc):
    cfg = load_config(doc)
    groups, zero_var = [], []
    per_rollout_obj, per_rollout_kl, old_terms = [], [], []
    clipped = outliers = 0
    for group in doc["groups"]:
        rewards = [float(r["reward"]) for r in group["rollouts"]]
        mean, std, adv = group_advantages(rewards, cfg)
        if std == 0:
            zero_var.append(group["id"])
        groups.append({"id": group["id"], "mean": mean, "std": std, "advantages": adv})
        for rollout, a in zip(group["rollouts"], adv):
            objs, kls, olds, c, o = rollout_terms(rollout, a, cfg)
            per_rollout_obj.append(sum(objs) / len(objs))
            per_rollout_kl.append(sum(kls) / len(kls))
            old_terms.extend(olds)
            clipped += c
            outliers += o
    objective = statistics.fmean(per_rollout_obj)
    kl = statistics.fmean(per_rollout_kl)
    policy_loss = -objective
    tokens = len(old_terms)
    result = {
        "loss": policy_loss + cfg["kl_coef"] * kl,
        "policy_loss": policy_loss,
        "kl": kl,
        "stats": {
            "tokens": tokens,
            "clip_fraction": clipped / tokens,
            "approx_kl": sum(old_terms) / tokens,
            "ratio_outliers": outliers,
        },
        "groups": groups,
        "diagnostics": {"zero_variance": zero_var, "skipped": [], "empty_mask": []},
        "error": None,
    }
    return _round(result)


def _round(value):
    if isinstance(value, float):
        value = round(value, 6)
        return 0.0 if value == 0 else value
    if isinstance(value, list):
        return [_round(v) for v in value]
    if isinstance(value, dict):
        return {k: _round(v) for k, v in value.items()}
    return value
