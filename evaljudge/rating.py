"""Deterministic regularized Bradley-Terry / Elo calibration and pipeline orchestration."""
import math

from .pairwise import (
    EvalJudgeError,
    OperationError,
    aggregate_multi_judge,
    debias_pairwise_judgments,
    validate_config,
)


def _validate_match(rec):
    if not isinstance(rec, dict):
        raise EvalJudgeError("each match must be an object")
    for key in ("model_a", "model_b", "winner"):
        if key not in rec:
            raise EvalJudgeError("match missing required field: " + key)
    ma, mb, winner = rec["model_a"], rec["model_b"], rec["winner"]
    if not isinstance(ma, str) or not ma.strip():
        raise EvalJudgeError("match model_a must be a non-empty string")
    if not isinstance(mb, str) or not mb.strip():
        raise EvalJudgeError("match model_b must be a non-empty string")
    if ma == mb:
        raise EvalJudgeError("match model_a and model_b must differ")
    if winner not in (ma, mb, "tie"):
        raise EvalJudgeError("match winner must be model_a, model_b or 'tie'")


def fit_bradley_terry(matches, prior=0.5, tol=1e-9, max_iter=10000, base_elo=1000.0, scale=400.0):
    """Regularized Bradley-Terry MLE via synchronous MM updates mapped to centered Elo.

    A symmetric all-pairs Dirichlet-style prior keeps undefeated / winless models and
    disconnected components finite. Iteration always starts from constant strengths with
    geometric-mean re-centering, so results are deterministic and reproducible.
    """
    if not isinstance(matches, list) or not matches:
        raise EvalJudgeError("matches must be a non-empty list")
    cfg = validate_config({
        "prior": prior,
        "tol": tol,
        "max_iter": max_iter,
        "base_elo": base_elo,
        "scale": scale,
    })
    prior, tol = cfg["prior"], cfg["tol"]
    max_iter, base_elo, scale = cfg["max_iter"], cfg["base_elo"], cfg["scale"]

    for rec in matches:
        _validate_match(rec)

    models = sorted({m["model_a"] for m in matches} | {m["model_b"] for m in matches})
    index = {m: i for i, m in enumerate(models)}
    k = len(models)

    wins = [[0.0] * k for _ in range(k)]       # wins[i][j]: fractional wins of i over j
    counts = [[0] * k for _ in range(k)]       # counts[i][j]: matches between i and j
    stats = {m: {"matches": 0, "wins": 0, "losses": 0, "ties": 0} for m in models}

    for rec in matches:
        i = index[rec["model_a"]]
        j = index[rec["model_b"]]
        ma, mb, winner = rec["model_a"], rec["model_b"], rec["winner"]
        counts[i][j] += 1
        counts[j][i] += 1
        stats[ma]["matches"] += 1
        stats[mb]["matches"] += 1
        if winner == ma:
            wins[i][j] += 1.0
            stats[ma]["wins"] += 1
            stats[mb]["losses"] += 1
        elif winner == mb:
            wins[j][i] += 1.0
            stats[mb]["wins"] += 1
            stats[ma]["losses"] += 1
        else:
            wins[i][j] += 0.5
            wins[j][i] += 0.5
            stats[ma]["ties"] += 1
            stats[mb]["ties"] += 1

    # Symmetric smoothing: each model gains `prior` pseudo-wins spread over all rivals,
    # and every pair gains 2*alpha pseudo-matches so the denominator stays symmetric.
    alpha = prior / (k - 1) if k > 1 else prior
    smoothed_wins = [0.0] * k
    pair_counts = [[0.0] * k for _ in range(k)]
    for i in range(k):
        smoothed_wins[i] = sum(wins[i]) + prior
        for j in range(k):
            if i != j:
                pair_counts[i][j] = counts[i][j] + 2.0 * alpha

    if k == 1:
        strengths = [1.0]
        iterations = 0
        converged = True
    else:
        strengths = [1.0] * k
        iterations = 0
        converged = False
        for iteration in range(1, max_iter + 1):
            raw = [0.0] * k
            for i in range(k):
                denom = 0.0
                for j in range(k):
                    if i != j:
                        denom += pair_counts[i][j] / (strengths[i] + strengths[j])
                raw[i] = smoothed_wins[i] / denom
            logs = [math.log(v) for v in raw]
            geo_mean = math.exp(sum(logs) / k)
            nxt = [v / geo_mean for v in raw]
            delta = max(abs(math.log(nxt[i]) - math.log(strengths[i])) for i in range(k))
            strengths = nxt
            iterations = iteration
            if delta < tol:
                converged = True
                break

    leaderboard = []
    for i, model in enumerate(models):
        st = stats[model]
        played = st["matches"]
        win_rate = round((st["wins"] + 0.5 * st["ties"]) / played, 4) if played else 0.0
        leaderboard.append({
            "rank": 0,
            "model": model,
            "elo": round(base_elo + scale * math.log10(strengths[i]), 4),
            "bt_strength": round(strengths[i], 6),
            "matches": played,
            "wins": st["wins"],
            "losses": st["losses"],
            "ties": st["ties"],
            "win_rate": win_rate,
        })

    leaderboard.sort(key=lambda row: (-row["elo"], -row["win_rate"], row["model"]))
    for rank, row in enumerate(leaderboard, 1):
        row["rank"] = rank

    convergence = {
        "converged": converged,
        "prior": prior,
        "tol": tol,
        "iterations": iterations,
        "max_iter": max_iter,
    }
    return leaderboard, convergence


def _evaluate_failure(error_code, message):
    return {
        "ok": False,
        "error_code": error_code,
        "error": message,
        "paired_results": [],
        "unpaired_records": [],
        "judge_stats": {},
        "aggregated_matches": [],
        "inter_judge_agreement": [],
        "overall_agreement_rate": None,
        "bt_convergence": None,
        "leaderboard": [],
    }


def evaluate_judgments(judgments, config=None):
    """Run the full debias -> aggregate -> Bradley-Terry pipeline for one operation."""
    cfg = validate_config(config)
    deb = debias_pairwise_judgments(judgments, require_paired=cfg["require_paired"])
    aggregated, agreement, overall = aggregate_multi_judge(deb["paired_results"])
    if aggregated:
        leaderboard, convergence = fit_bradley_terry(
            aggregated,
            prior=cfg["prior"],
            tol=cfg["tol"],
            max_iter=cfg["max_iter"],
            base_elo=cfg["base_elo"],
            scale=cfg["scale"],
        )
    else:
        leaderboard, convergence = [], {
            "converged": True,
            "prior": cfg["prior"],
            "tol": cfg["tol"],
            "iterations": 0,
            "max_iter": cfg["max_iter"],
        }
    return {
        **deb,
        "aggregated_matches": aggregated,
        "inter_judge_agreement": agreement,
        "overall_agreement_rate": overall,
        "bt_convergence": convergence,
        "leaderboard": leaderboard,
    }


def evaluate_case(case, default_name="case"):
    """Validate and execute every operation in a case, isolating per-op data failures."""
    if isinstance(case, dict) and isinstance(case.get("name"), str):
        name = case["name"]
    else:
        name = default_name
    try:
        if not isinstance(case, dict):
            raise EvalJudgeError("case must be an object")
        operations = case.get("operations")
        if not isinstance(operations, list) or not operations:
            raise EvalJudgeError("case requires non-empty operations")

        results = []
        for op in operations:
            if not isinstance(op, dict):
                raise EvalJudgeError("each operation must be an object")
            kind = op.get("op")
            cfg = validate_config(op.get("config"))
            try:
                if kind == "evaluate":
                    out = evaluate_judgments(op.get("judgments"), cfg)
                elif kind == "pair_audit":
                    out = debias_pairwise_judgments(
                        op.get("judgments"), require_paired=cfg["require_paired"]
                    )
                elif kind == "rank":
                    board, conv = fit_bradley_terry(
                        op.get("matches", []),
                        prior=cfg["prior"],
                        tol=cfg["tol"],
                        max_iter=cfg["max_iter"],
                        base_elo=cfg["base_elo"],
                        scale=cfg["scale"],
                    )
                    out = {
                        "ok": True,
                        "error_code": None,
                        "error": None,
                        "bt_convergence": conv,
                        "leaderboard": board,
                    }
                else:
                    raise EvalJudgeError("unsupported op: " + repr(kind))
            except OperationError as exc:
                if kind == "rank":
                    out = {
                        "ok": False,
                        "error_code": exc.error_code,
                        "error": str(exc),
                        "bt_convergence": None,
                        "leaderboard": [],
                    }
                else:
                    out = _evaluate_failure(exc.error_code, str(exc))
            results.append({"op": kind, **out})

        return {"name": name, "valid": True, "error": None, "results": results}
    except EvalJudgeError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
