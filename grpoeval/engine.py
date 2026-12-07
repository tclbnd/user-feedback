"""Group-relative advantages and clipped policy loss audit.

口径依据：
- DeepSeekMath GRPO：组内奖励标准化优势 + 比率裁剪目标 + 非负 KL 惩罚；
- DAPO：非对称裁剪 clip_low / clip_high，token 级归约；
- Dr. GRPO：去标准差归一（优势只减组均值，不除标准差）；
- Schulman《Approximating KL Divergence》的非负 k2 估计
  exp(d) - 1 - d（d = logp_new - logp_ref）；approx_kl 为同一估计把
  logp_ref 换成 logp_old，因此两者恒非负，不会再出现负的批均值。
"""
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

_TOP_KEYS = frozenset(("config", "groups"))
_GROUP_KEYS = frozenset(("id", "rollouts"))
_ROLLOUT_KEYS = frozenset(("id", "reward", "logp_new", "logp_old", "logp_ref", "action_mask"))
_REWARD_KEYS = frozenset(("outcome", "process"))
# exp 截断到该上界：再大的有限双精度值已无法可靠区分，且保证 JSON 可序列化。
_EXP_CAP = 1e300


class GrpoEvalError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _is_finite_number(value):
    """bool 不是数值；NaN/Inf 一律拒绝。"""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _safe_exp(x):
    """带上下界截断的 exp，极端 log 比率不再 OverflowError，且结果恒有限。"""
    if x >= math.log(_EXP_CAP):
        return _EXP_CAP
    if x <= -math.log(_EXP_CAP):
        return 0.0
    return math.exp(x)


def load_config(doc):
    if not isinstance(doc, dict) or set(doc) - _TOP_KEYS:
        raise GrpoEvalError("INVALID_FIXTURE")
    if not isinstance(doc.get("groups"), list):
        raise GrpoEvalError("INVALID_FIXTURE")
    raw_cfg = doc.get("config")
    if raw_cfg is None:
        return dict(DEFAULTS)
    if not isinstance(raw_cfg, dict):
        raise GrpoEvalError("INVALID_CONFIG")
    cfg = dict(DEFAULTS)
    for key, value in raw_cfg.items():
        if key not in DEFAULTS:
            raise GrpoEvalError("INVALID_CONFIG")
        cfg[key] = value
    if cfg["advantage"] not in ("grpo", "dr_grpo"):
        raise GrpoEvalError("INVALID_CONFIG")
    if cfg["reduction"] not in ("seq_mean", "token_mean"):
        raise GrpoEvalError("INVALID_CONFIG")
    for key in ("eps", "clip_low", "clip_high", "kl_coef", "ratio_alarm", "process_weight"):
        if not _is_finite_number(cfg[key]):
            raise GrpoEvalError("INVALID_CONFIG")
    if cfg["eps"] < 0:
        raise GrpoEvalError("INVALID_CONFIG")
    if not (0 <= cfg["clip_low"] < 1) or cfg["clip_high"] < 0:
        raise GrpoEvalError("INVALID_CONFIG")
    if cfg["ratio_alarm"] < 1 or cfg["kl_coef"] < 0 or not (0 <= cfg["process_weight"] <= 1):
        raise GrpoEvalError("INVALID_CONFIG")
    return cfg


def _reward_value(reward, cfg):
    """reward 为数或 {outcome, process}，按 (1-w)*outcome + w*process 合并。"""
    if _is_finite_number(reward):
        return float(reward)
    if not isinstance(reward, dict) or set(reward) != _REWARD_KEYS:
        raise GrpoEvalError("INVALID_REWARD")
    outcome, process = reward["outcome"], reward["process"]
    if not (_is_finite_number(outcome) and _is_finite_number(process)):
        raise GrpoEvalError("INVALID_REWARD")
    w = cfg["process_weight"]
    return (1.0 - w) * float(outcome) + w * float(process)


def _parse_document(doc, cfg):
    """全量结构校验并规范化 groups；畸形输入映射到 README 的错误码。"""
    if not isinstance(doc, dict) or set(doc) - _TOP_KEYS:
        raise GrpoEvalError("INVALID_FIXTURE")
    if not isinstance(doc.get("groups"), list):
        raise GrpoEvalError("INVALID_FIXTURE")
    seen_ids = set()
    parsed_groups = []
    for group in doc["groups"]:
        if not isinstance(group, dict) or set(group) - _GROUP_KEYS:
            raise GrpoEvalError("INVALID_GROUP")
        gid = group.get("id")
        if not isinstance(gid, str):
            raise GrpoEvalError("INVALID_GROUP")
        if gid in seen_ids:
            raise GrpoEvalError("DUPLICATE_ID")
        seen_ids.add(gid)
        rollouts = group.get("rollouts")
        if not isinstance(rollouts, list) or not rollouts:
            raise GrpoEvalError("INVALID_GROUP")
        parsed_rollouts = []
        for rollout in rollouts:
            if not isinstance(rollout, dict) or set(rollout) - _ROLLOUT_KEYS:
                raise GrpoEvalError("INVALID_ROLLOUT")
            rid = rollout.get("id")
            if not isinstance(rid, str):
                raise GrpoEvalError("INVALID_ROLLOUT")
            if rid in seen_ids:
                raise GrpoEvalError("DUPLICATE_ID")
            seen_ids.add(rid)
            mask = rollout.get("action_mask")
            if not isinstance(mask, list) or not mask or any(m not in (0, 1) for m in mask):
                raise GrpoEvalError("INVALID_MASK")
            n = len(mask)
            fields = {}
            for name in ("logp_new", "logp_old", "logp_ref"):
                seq = rollout.get(name)
                if not isinstance(seq, list) or len(seq) != n:
                    raise GrpoEvalError("LENGTH_MISMATCH")
                fields[name] = seq
            for i in range(n):
                if mask[i] == 0:
                    continue  # 被 mask 的位置不计，logp 允许为 null
                for name in ("logp_new", "logp_old", "logp_ref"):
                    value = fields[name][i]
                    if value is None:
                        raise GrpoEvalError("INVALID_ROLLOUT")
                    if not _is_finite_number(value):
                        raise GrpoEvalError("NONFINITE_LOGP")
            parsed_rollouts.append({
                "id": rid,
                "reward": _reward_value(rollout.get("reward"), cfg),
                "mask": mask,
                "logp_new": fields["logp_new"],
                "logp_old": fields["logp_old"],
                "logp_ref": fields["logp_ref"],
            })
        parsed_groups.append({"id": gid, "rollouts": parsed_rollouts})
    return parsed_groups


def group_advantages(rewards, cfg):
    """组内样本标准差 ddof=1，eps 只加在标准差上；Dr. GRPO 去标准差归一。

    不足 2 条采样无法估计组内离散度，返回 (mean, None, None) 由调用方跳过。
    """
    mean = statistics.fmean(rewards)
    if len(rewards) < 2:
        return mean, None, None
    std = statistics.stdev(rewards)
    if cfg["advantage"] == "dr_grpo":
        advantages = [r - mean for r in rewards]
    elif std == 0.0:
        # 全组奖励相等：优势为 0，不做 0/eps 的伪放大。
        advantages = [0.0 for _ in rewards]
    else:
        scale = math.sqrt(std * std + cfg["eps"])
        advantages = [(r - mean) / scale for r in rewards]
    return mean, std, advantages


def _token_terms(rollout, adv, cfg):
    """逐有效 token 计算裁剪目标、Schulman k2 KL 与统计量。"""
    low_bound = 1.0 - cfg["clip_low"]
    high_bound = 1.0 + cfg["clip_high"]
    log_alarm = math.log(cfg["ratio_alarm"])
    objs, kl_terms, old_terms = [], [], []
    clipped = outliers = 0
    for new, old, ref, keep in zip(
        rollout["logp_new"], rollout["logp_old"],
        rollout["logp_ref"], rollout["mask"],
    ):
        if not keep:
            continue
        delta = float(new) - float(old)
        ratio = _safe_exp(delta)
        clipped_ratio = min(max(ratio, low_bound), high_bound)
        objs.append(min(ratio * adv, clipped_ratio * adv))
        # Schulman 非负 k2：exp(d)-1-d。ref 口径计入 kl，old 口径计入 approx_kl。
        d_ref = float(new) - float(ref)
        kl_terms.append(_safe_exp(d_ref) - 1.0 - d_ref)
        old_terms.append(_safe_exp(delta) - 1.0 - delta)
        if ratio < low_bound or ratio > high_bound:
            clipped += 1
        # 对数空间判 [1/alarm, alarm]，极端比率不再触发 OverflowError。
        if delta < -log_alarm or delta > log_alarm:
            outliers += 1
    return objs, kl_terms, old_terms, clipped, outliers


def evaluate(doc):
    cfg = load_config(doc)
    groups_doc = _parse_document(doc, cfg)

    groups_out = []
    zero_variance, skipped, empty_mask = [], [], []
    # seq_mean：先按采样平均，再对采样取均值；token_mean：全部有效 token 汇总平均。
    seq_obj, seq_kl = [], []
    sum_obj = sum_kl = 0.0
    total_clipped = total_outliers = total_tokens = 0
    all_old_terms = []

    for group in groups_doc:
        gid = group["id"]
        rewards = [r["reward"] for r in group["rollouts"]]
        mean, std, advantages = group_advantages(rewards, cfg)
        if advantages is None:
            skipped.append(gid)
            groups_out.append({
                "id": gid, "mean": None, "std": None, "advantages": None,
            })
            continue
        if std == 0.0:
            zero_variance.append(gid)
        groups_out.append({"id": gid, "mean": mean, "std": std, "advantages": advantages})
        for rollout, adv in zip(group["rollouts"], advantages):
            objs, kl_terms, old_terms, clipped, outliers = _token_terms(rollout, adv, cfg)
            total_clipped += clipped
            total_outliers += outliers
            n_tokens = len(objs)
            if n_tokens == 0:
                # 无有效 token 的采样仅计入优势，不进损失与 token 统计。
                empty_mask.append(rollout["id"])
                continue
            total_tokens += n_tokens
            all_old_terms.extend(old_terms)
            seq_obj.append(sum(objs) / n_tokens)
            seq_kl.append(sum(kl_terms) / n_tokens)
            sum_obj += sum(objs)
            sum_kl += sum(kl_terms)

    if total_tokens == 0:
        # 契约：tokens=0 时所有浮点字段为 null。
        result = {
            "loss": None,
            "policy_loss": None,
            "kl": None,
            "stats": {
                "tokens": 0,
                "clip_fraction": None,
                "approx_kl": None,
                "ratio_outliers": total_outliers,
            },
            "groups": groups_out,
            "diagnostics": {
                "zero_variance": zero_variance,
                "skipped": skipped,
                "empty_mask": empty_mask,
            },
            "error": None,
        }
        return _round(result)

    if cfg["reduction"] == "token_mean":
        objective = sum_obj / total_tokens
        kl = sum_kl / total_tokens
    else:
        objective = statistics.fmean(seq_obj)
        kl = statistics.fmean(seq_kl)
    policy_loss = -objective
    result = {
        "loss": policy_loss + cfg["kl_coef"] * kl,
        "policy_loss": policy_loss,
        "kl": kl,
        "stats": {
            "tokens": total_tokens,
            "clip_fraction": total_clipped / total_tokens,
            "approx_kl": sum(all_old_terms) / total_tokens,
            "ratio_outliers": total_outliers,
        },
        "groups": groups_out,
        "diagnostics": {
            "zero_variance": zero_variance,
            "skipped": skipped,
            "empty_mask": empty_mask,
        },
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
