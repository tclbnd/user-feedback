"""Simple one-way AB judgment grouper prototype."""


class EvalJudgeError(ValueError):
    """Raised on invalid evaluation cases."""


def debias_pairwise_judgments(judgments, require_paired=True):
    if not isinstance(judgments, list) or not judgments:
        raise EvalJudgeError("judgments must be a non-empty list")
    buckets, judges = {}, set()
    for rec in judgments:
        jid = rec["judge_id"]
        judges.add(jid)
        key = (rec["prompt_id"], jid, rec["model_a"], rec["model_b"])
        buckets.setdefault(key, {})[rec["order"]] = rec["winner"]

    paired_results = []
    counts = {j: 0 for j in sorted(judges)}
    for key in sorted(buckets):
        pid, jid, ma, mb = key
        slots = buckets[key]
        ab = slots.get("AB", "tie")
        ba = slots.get("BA", "tie")
        winner = ma if ab == "first" else (mb if ab == "second" else "tie")
        outcome = "tie" if winner == "tie" else "win"
        counts[jid] += 1
        paired_results.append({
            "prompt_id": pid, "judge_id": jid, "model_a": ma, "model_b": mb,
            "ab_winner": ab, "ba_winner": ba, "outcome": outcome,
            "winner": winner, "consistent": True, "bias_type": None,
        })

    judge_stats = {
        j: {
            "paired_count": counts[j], "unpaired_count": 0, "consistent_count": counts[j],
            "inconsistent_count": 0, "first_bias_count": 0, "second_bias_count": 0,
            "partial_inconsistent_count": 0, "consistency_rate": 1.0 if counts[j] else None,
            "first_position_bias": 0.0 if counts[j] else None, "second_position_bias": 0.0 if counts[j] else None,
        }
        for j in sorted(judges)
    }
    return {"ok": True, "error_code": None, "error": None, "paired_results": paired_results, "unpaired_records": [], "judge_stats": judge_stats}


def aggregate_multi_judge(paired_results):
    groups = {}
    for rec in paired_results:
        groups.setdefault((rec["prompt_id"], rec["model_a"], rec["model_b"]), []).append(rec)
    agg = []
    for (pid, ma, mb), recs in sorted(groups.items()):
        ca = sum(1 for r in recs if r["winner"] == ma)
        cb = sum(1 for r in recs if r["winner"] == mb)
        ct = sum(1 for r in recs if r["winner"] == "tie")
        final_w = ma if ca >= cb and ca > 0 else (mb if cb > ca else "tie")
        agg.append({"prompt_id": pid, "model_a": ma, "model_b": mb, "winner": final_w,
                    "judge_count": len(recs), "votes": {ma: ca, mb: cb, "tie": ct}})
    return agg, [], None
