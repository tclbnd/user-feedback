"""Batch evaluator for plain DPO on complete sequences."""

import math


def _logp_delta(side):
    return sum(side["policy_logps"]) - sum(side.get("ref_logps") or [])


def evaluate_batch(method, beta, samples, label_smoothing=0.0, gamma=0.5):
    rows = []
    chosen_deltas = []
    for sample in samples:
        chosen_delta = _logp_delta(sample["chosen"])
        chosen_deltas.append(chosen_delta)
        chosen = beta * chosen_delta
        rejected = beta * _logp_delta(sample["rejected"])
        margin = chosen - rejected
        loss = math.log(1 + math.exp(-margin))
        rows.append({
            "sample_id": sample["sample_id"],
            "chosen_reward": chosen,
            "rejected_reward": rejected,
            "margin": margin,
            "loss": loss,
        })

    count = len(rows)

    def mean(key):
        return round(sum(row[key] for row in rows) / count, 6)

    return {
        "op": "evaluate_batch",
        "method": method,
        "ok": True,
        "error_code": None,
        "valid_count": count,
        "skipped_samples": [],
        "mean_loss": mean("loss"),
        "reward_accuracy": round(sum(row["margin"] > 0 for row in rows) / count, 6),
        "mean_chosen_reward": mean("chosen_reward"),
        "mean_rejected_reward": mean("rejected_reward"),
        "mean_margin": mean("margin"),
        "chosen_logp_delta": round(sum(chosen_deltas) / count, 6),
        "per_sample": [
            {"sample_id": row["sample_id"], "chosen_reward": round(row["chosen_reward"], 6),
             "rejected_reward": round(row["rejected_reward"], 6),
             "margin": round(row["margin"], 6), "loss": round(row["loss"], 6)}
            for row in rows
        ],
        "diagnostics": [],
    }


def run_scenario(operations):
    results = []
    for item in operations:
        if item["op"] != "evaluate_batch":
            raise ValueError("unknown operation")
        results.append(evaluate_batch(item["method"], item["beta"], item["samples"]))
    return results
