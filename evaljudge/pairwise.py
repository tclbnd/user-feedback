"""Pairwise position debiasing, judge-bias statistics and multi-judge aggregation."""
import math


class EvalJudgeError(ValueError):
    """Raised on structurally invalid evaluation cases."""


class OperationError(EvalJudgeError):
    """Data-level operation failure carrying a stable error_code (case stays valid)."""

    def __init__(self, error_code, message):
        super().__init__(message)
        self.error_code = error_code


_CONFIG_DEFAULTS = {
    "require_paired": True,
    "prior": 0.5,
    "tol": 1e-9,
    "max_iter": 10000,
    "base_elo": 1000.0,
    "scale": 400.0,
}


def _is_nonempty_str(value):
    return isinstance(value, str) and not isinstance(value, bool) and bool(value.strip())


def _is_finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def validate_config(config):
    """Validate and fill defaults for an operation-level config mapping."""
    if config is None:
        return dict(_CONFIG_DEFAULTS)
    if not isinstance(config, dict):
        raise EvalJudgeError("config must be an object")
    cfg = dict(_CONFIG_DEFAULTS)
    for key, value in config.items():
        if key in _CONFIG_DEFAULTS:
            cfg[key] = value
    if not isinstance(cfg["require_paired"], bool):
        raise EvalJudgeError("config.require_paired must be a boolean")
    if not _is_finite_number(cfg["prior"]) or cfg["prior"] <= 0:
        raise EvalJudgeError("config.prior must be a positive finite number")
    if not _is_finite_number(cfg["tol"]) or cfg["tol"] <= 0:
        raise EvalJudgeError("config.tol must be a positive finite number")
    if isinstance(cfg["max_iter"], bool) or not isinstance(cfg["max_iter"], int) or cfg["max_iter"] <= 0:
        raise EvalJudgeError("config.max_iter must be a positive integer")
    if not _is_finite_number(cfg["base_elo"]):
        raise EvalJudgeError("config.base_elo must be a finite number")
    if not _is_finite_number(cfg["scale"]) or cfg["scale"] <= 0:
        raise EvalJudgeError("config.scale must be a positive finite number")
    return cfg


def _validate_judgment(rec):
    if not isinstance(rec, dict):
        raise EvalJudgeError("each judgment must be an object")
    for key in ("prompt_id", "judge_id", "model_a", "model_b", "order", "winner"):
        if key not in rec:
            raise EvalJudgeError("judgment missing required field: " + key)
    for key in ("prompt_id", "judge_id", "model_a", "model_b"):
        if not _is_nonempty_str(rec[key]):
            raise EvalJudgeError("judgment field " + key + " must be a non-empty string")
    if rec["model_a"] == rec["model_b"]:
        raise EvalJudgeError("judgment model_a and model_b must differ")
    if rec["order"] not in ("AB", "BA"):
        raise EvalJudgeError("judgment order must be 'AB' or 'BA'")
    if rec["winner"] not in ("first", "second", "tie"):
        raise EvalJudgeError("judgment winner must be 'first', 'second' or 'tie'")


def _canonicalize(rec):
    """Return the record normalized to canonical pair orientation."""
    ma, mb = rec["model_a"], rec["model_b"]
    order = rec["order"]
    if ma < mb:
        canon_a, canon_b, canon_order = ma, mb, order
    else:
        canon_a, canon_b = mb, ma
        canon_order = "BA" if order == "AB" else "AB"
    return {
        "prompt_id": rec["prompt_id"],
        "judge_id": rec["judge_id"],
        "model_a": canon_a,
        "model_b": canon_b,
        "order": canon_order,
        "winner": rec["winner"],
    }


def _resolve_pick(canon_order, winner, canon_a, canon_b):
    """Resolve a displayed-slot winner to a canonical model name or 'tie'."""
    if winner == "tie":
        return "tie"
    if winner == "first":
        slot = canon_order  # first slot holds canon_a for AB, canon_b for BA
    else:
        slot = "BA" if canon_order == "AB" else "AB"
    return canon_a if slot == "AB" else canon_b


def _empty_judge_stats():
    return {
        "paired_count": 0,
        "unpaired_count": 0,
        "consistent_count": 0,
        "inconsistent_count": 0,
        "first_bias_count": 0,
        "second_bias_count": 0,
        "partial_inconsistent_count": 0,
        "consistency_rate": None,
        "first_position_bias": None,
        "second_position_bias": None,
    }


def debias_pairwise_judgments(judgments, require_paired=True):
    """Merge AB/BA half-rounds into canonical pairs and measure per-judge position bias.

    Complete pairs are classified as genuine wins, genuine ties or position-inconsistent
    ties. When require_paired is true a missing counterpart raises an OperationError
    (UNPAIRED_JUDGMENT); otherwise the orphan half-rounds are quarantined in
    unpaired_records and excluded from every downstream statistic.
    """
    if not isinstance(judgments, list) or not judgments:
        raise EvalJudgeError("judgments must be a non-empty list")
    if not isinstance(require_paired, bool):
        raise EvalJudgeError("require_paired must be a boolean")

    records = []
    for rec in judgments:
        _validate_judgment(rec)
        records.append(_canonicalize(rec))

    # Duplicate detection on the fully canonical round identity.
    seen = set()
    for rec in records:
        identity = (rec["prompt_id"], rec["judge_id"], rec["model_a"],
                    rec["model_b"], rec["order"])
        if identity in seen:
            raise OperationError(
                "DUPLICATE_JUDGMENT",
                "duplicate judgment for (prompt_id, judge_id, canonical pair, order)",
            )
        seen.add(identity)

    buckets = {}
    for rec in records:
        key = (rec["prompt_id"], rec["judge_id"], rec["model_a"], rec["model_b"])
        buckets.setdefault(key, {})[rec["order"]] = rec

    judge_ids = sorted({rec["judge_id"] for rec in records})
    judge_stats = {jid: _empty_judge_stats() for jid in judge_ids}
    unpaired_records = []
    paired_results = []

    for key in sorted(buckets):
        pid, jid, canon_a, canon_b = key
        slots = buckets[key]
        if "AB" not in slots or "BA" not in slots:
            for order in sorted(slots):
                unpaired_records.append(slots[order])
                judge_stats[jid]["unpaired_count"] += 1
            continue

        ab_rec, ba_rec = slots["AB"], slots["BA"]
        ab_pick = _resolve_pick("AB", ab_rec["winner"], canon_a, canon_b)
        ba_pick = _resolve_pick("BA", ba_rec["winner"], canon_a, canon_b)
        st = judge_stats[jid]
        st["paired_count"] += 1

        if ab_pick == ba_pick and ab_pick != "tie":
            outcome, winner, consistent, bias_type = "win", ab_pick, True, None
            st["consistent_count"] += 1
        elif ab_pick == "tie" and ba_pick == "tie":
            outcome, winner, consistent, bias_type = "tie", "tie", True, None
            st["consistent_count"] += 1
        else:
            outcome, winner, consistent = "position_inconsistent", "tie", False
            st["inconsistent_count"] += 1
            if ab_rec["winner"] == "first" and ba_rec["winner"] == "first":
                bias_type = "first"
                st["first_bias_count"] += 1
            elif ab_rec["winner"] == "second" and ba_rec["winner"] == "second":
                bias_type = "second"
                st["second_bias_count"] += 1
            else:
                bias_type = "partial"
                st["partial_inconsistent_count"] += 1

        paired_results.append({
            "prompt_id": pid,
            "judge_id": jid,
            "model_a": canon_a,
            "model_b": canon_b,
            "ab_winner": ab_pick,
            "ba_winner": ba_pick,
            "outcome": outcome,
            "winner": winner,
            "consistent": consistent,
            "bias_type": bias_type,
        })

    if require_paired and unpaired_records:
        raise OperationError(
            "UNPAIRED_JUDGMENT",
            str(len(unpaired_records)) + " judgment(s) lack their AB/BA counterpart",
        )

    for st in judge_stats.values():
        paired = st["paired_count"]
        if paired:
            st["consistency_rate"] = round(st["consistent_count"] / paired, 4)
            st["first_position_bias"] = round(st["first_bias_count"] / paired, 4)
            st["second_position_bias"] = round(st["second_bias_count"] / paired, 4)

    return {
        "ok": True,
        "error_code": None,
        "error": None,
        "paired_results": paired_results,
        "unpaired_records": unpaired_records,
        "judge_stats": judge_stats,
    }


def aggregate_multi_judge(paired_results):
    """Plurality-vote aggregation plus pairwise inter-judge agreement analytics.

    Returns (aggregated_matches, inter_judge_agreement, overall_agreement_rate).
    Position-inconsistent pairs vote as ties; any tie for the highest plurality is a
    tie match. Agreement is computed over judges sharing the same canonical pair.
    """
    if not isinstance(paired_results, list):
        raise EvalJudgeError("paired_results must be a list")

    groups = {}
    for rec in paired_results:
        group_key = (rec["prompt_id"], rec["model_a"], rec["model_b"])
        groups.setdefault(group_key, []).append(rec)

    aggregated_matches = []
    for (pid, canon_a, canon_b), recs in sorted(groups.items()):
        votes = {canon_a: 0, canon_b: 0, "tie": 0}
        for rec in recs:
            votes[rec["winner"]] += 1
        va, vb, vt = votes[canon_a], votes[canon_b], votes["tie"]
        if va > vb and va > vt:
            final_winner = canon_a
        elif vb > va and vb > vt:
            final_winner = canon_b
        else:
            final_winner = "tie"
        aggregated_matches.append({
            "prompt_id": pid,
            "model_a": canon_a,
            "model_b": canon_b,
            "winner": final_winner,
            "judge_count": len(recs),
            "votes": votes,
        })

    # Pairwise judge agreement on shared canonical pairs.
    judge_votes = {}
    for rec in paired_results:
        pair_key = (rec["prompt_id"], rec["model_a"], rec["model_b"])
        judge_votes.setdefault(rec["judge_id"], {})[pair_key] = rec["winner"]

    judge_ids = sorted(judge_votes)
    inter_judge_agreement = []
    total_shared = 0
    total_agreed = 0
    for idx, ja in enumerate(judge_ids):
        for jb in judge_ids[idx + 1:]:
            shared = set(judge_votes[ja]) & set(judge_votes[jb])
            if not shared:
                continue
            agreed = sum(1 for key in shared if judge_votes[ja][key] == judge_votes[jb][key])
            total_shared += len(shared)
            total_agreed += agreed
            inter_judge_agreement.append({
                "judge_a": ja,
                "judge_b": jb,
                "shared_pairs": len(shared),
                "agreed_pairs": agreed,
                "agreement_rate": round(agreed / len(shared), 4),
            })

    overall = round(total_agreed / total_shared, 4) if total_shared else None
    return aggregated_matches, inter_judge_agreement, overall
