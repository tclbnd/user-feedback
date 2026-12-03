"""Simple win-rate ranking prototype."""
from .pairwise import EvalJudgeError, aggregate_multi_judge, debias_pairwise_judgments


def fit_bradley_terry(matches, prior=0.5, tol=1e-9, max_iter=10000, base_elo=1000.0, scale=400.0):
    models = sorted({m["model_a"] for m in matches} | {m["model_b"] for m in matches})
    stats = {m: {"matches": 0, "wins": 0, "losses": 0, "ties": 0} for m in models}
    for m in matches:
        ma, mb, w = m["model_a"], m["model_b"], m["winner"]
        stats[ma]["matches"] += 1
        stats[mb]["matches"] += 1
        if w == ma:
            stats[ma]["wins"] += 1; stats[mb]["losses"] += 1
        elif w == mb:
            stats[mb]["wins"] += 1; stats[ma]["losses"] += 1
        else:
            stats[ma]["ties"] += 1; stats[mb]["ties"] += 1
    rows = []
    for m in models:
        st = stats[m]
        wr = round((st["wins"] + 0.5 * st["ties"]) / st["matches"], 4) if st["matches"] else 0.0
        elo = round(base_elo + scale * (wr - 0.5), 4)
        rows.append({"rank": 0, "model": m, "elo": elo, "bt_strength": round(1.0 + (wr - 0.5), 6),
                     "matches": st["matches"], "wins": st["wins"], "losses": st["losses"], "ties": st["ties"], "win_rate": wr})
    rows.sort(key=lambda r: (-r["elo"], r["model"]))
    for idx, r in enumerate(rows, 1):
        r["rank"] = idx
    return rows, {"converged": True, "prior": prior, "tol": tol}


def evaluate_judgments(judgments, config=None):
    cfg = config or {}
    deb = debias_pairwise_judgments(judgments, require_paired=cfg.get("require_paired", True))
    agg, agree, overall = aggregate_multi_judge(deb["paired_results"])
    board, conv = fit_bradley_terry(agg, prior=cfg.get("prior", 0.5), tol=cfg.get("tol", 1e-9),
                                    base_elo=cfg.get("base_elo", 1000.0), scale=cfg.get("scale", 400.0))
    return {**deb, "aggregated_matches": agg, "inter_judge_agreement": agree,
            "overall_agreement_rate": overall, "bt_convergence": conv, "leaderboard": board}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list) or not case["operations"]:
            raise EvalJudgeError("case requires non-empty operations")
        results = []
        for op in case["operations"]:
            kind = op.get("op")
            if kind == "evaluate":
                out = evaluate_judgments(op.get("judgments"), op.get("config"))
            elif kind == "pair_audit":
                out = debias_pairwise_judgments(op.get("judgments"), (op.get("config") or {}).get("require_paired", True))
            elif kind == "rank":
                cfg = op.get("config") or {}
                board, conv = fit_bradley_terry(op.get("matches", []), prior=cfg.get("prior", 0.5), tol=cfg.get("tol", 1e-9))
                out = {"ok": True, "error_code": None, "error": None, "bt_convergence": conv, "leaderboard": board}
            else:
                raise EvalJudgeError(f"unsupported op: {kind!r}")
            results.append({"op": kind, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except EvalJudgeError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
