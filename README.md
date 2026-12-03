# evaljudge

Zero-dependency Python 3.9 LLM-as-a-Judge pairwise position-debiasing, multi-judge agreement analytics, and deterministic Bradley-Terry / Elo ranking engine.

## Layout

- `evaljudge/__init__.py`, `evaljudge/pairwise.py`, `evaljudge/rating.py`: Exports `EvalJudgeError`, `OperationError`, `validate_config`, `debias_pairwise_judgments`, `aggregate_multi_judge`, `fit_bradley_terry`, `evaluate_judgments`, `evaluate_case`.
- `evaljudge_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_eval.json`, `strict_eval.json`); `tests/test_evaljudge.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B evaljudge_check.py fixtures/basic_eval.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are structurally valid, `1` if any fails structural validation or JSON reading, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (non-empty `list`):
  - `evaluate`: `{"op": "evaluate", "judgments": list[dict], "config"?: {...}}` (full pipeline: debias + multi-judge aggregation + BT/Elo leaderboard).
  - `pair_audit`: `{"op": "pair_audit", "judgments": list[dict], "config"?: {"require_paired"?: bool}}` (position-debiasing and per-judge stats only).
  - `rank`: `{"op": "rank", "matches": list[dict], "config"?: {...}}` (direct BT/Elo calibration on aggregated matches `{"model_a", "model_b", "winner"}`).

Each judgment record requires:
- `prompt_id`, `judge_id`, `model_a`, `model_b`: non-empty strings (whitespace-only rejected) with `model_a != model_b`.
- `order`: `"AB"` (`first=model_a, second=model_b`) or `"BA"` (`first=model_b, second=model_a`).
- `winner`: `"first"`, `"second"`, or `"tie"` (referring to the displayed slot order for that round).

`config` options (defaults):
- `require_paired` (`bool`, `true`): reject unpaired half-rounds with `UNPAIRED_JUDGMENT` when `true`; quarantine them in `unpaired_records` and exclude from all downstream stats when `false`.
- `prior` (positive finite float, non-bool, `0.5`): symmetric regularization prior weight per model.
- `tol` (positive finite float, non-bool, `1e-9`): convergence tolerance on max log-strength delta.
- `max_iter` (positive int, non-bool, `10000`): maximum MM iterations.
- `base_elo` (finite float, non-bool, `1000.0`) and `scale` (positive finite float, non-bool, `400.0`).

Structural errors (non-dict case, empty `operations`, unknown `op`, empty `judgments`/`matches`, invalid `order`/`winner`, `model_a == model_b`, invalid `config` types/ranges) raise `EvalJudgeError` and return `valid: false` with exit code `1`.

## Debiasing, Multi-Judge & Bradley-Terry Rules

- **Canonical pair orientation**: Every judgment is normalized to `canon_a = min(model_a, model_b)`, `canon_b = max(model_a, model_b)`. If `model_a > model_b`, `order` flips (`"AB" <-> "BA"`) while `winner` (`"first"`/`"second"`/`"tie"`) stays unchanged because displayed slots did not change. Duplicate `(prompt_id, judge_id, canon_a, canon_b, canon_order)` records fail the operation with `error_code: "DUPLICATE_JUDGMENT"`.
- **Position-bias elimination** for each complete `(AB, BA)` pair:
  - Resolve displayed picks: `ab_pick` (`first -> canon_a`, `second -> canon_b`, `tie -> "tie"`), `ba_pick` (`first -> canon_b`, `second -> canon_a`, `tie -> "tie"`).
  - If `ab_pick == ba_pick` and is a model name: `outcome = "win"`, `winner = ab_pick`, `consistent = true`, `bias_type = null`.
  - If `ab_pick == ba_pick == "tie"`: `outcome = "tie"`, `winner = "tie"`, `consistent = true`, `bias_type = null`.
  - Otherwise: `outcome = "position_inconsistent"`, `winner = "tie"` (counted as fractional tie), `consistent = false`, and `bias_type` is `"first"` (both rounds picked `"first"`), `"second"` (both rounds picked `"second"`), or `"partial"` (one win + one tie).
- **Per-judge statistics (`judge_stats`)**: Keyed by sorted `judge_id`, reporting `paired_count`, `unpaired_count`, `consistent_count`, `inconsistent_count`, `first_bias_count`, `second_bias_count`, `partial_inconsistent_count`, plus 4-decimal rates `consistency_rate`, `first_position_bias`, `second_position_bias` (`null` when `paired_count == 0`).
- **Multi-judge majority vote & inter-judge agreement**:
  - Group complete debiased pairs by `(prompt_id, canon_a, canon_b)` (sorted). Each judge votes for `canon_a`, `canon_b`, or `"tie"` (with `position_inconsistent` mapped to `"tie"`). Plurality winner wins strictly if its count exceeds both other counts; any tie for highest vote yields `"tie"`.
  - For each judge pair `(judge_a, judge_b)` (`judge_a < judge_b`) sharing at least one `(prompt_id, canon_a, canon_b)` complete pair, compute `shared_pairs`, `agreed_pairs`, and `agreement_rate = round(agreed_pairs / shared_pairs, 4)`. `overall_agreement_rate` is `round(sum(agreed) / sum(shared), 4)` (or `null` if zero shared pairs).
- **Deterministic regularized Bradley-Terry MLE & Elo calibration**:
  - Models $M$ sorted alphabetically ($K = |M|$). From `aggregated_matches` (or `matches`), accumulate win matrix $W_{ij}$ (`+1.0` for win, `+0.5` each for tie) and match counts $n_{ij} = W_{ij} + W_{ji}$.
  - For $K \ge 2$, apply symmetric all-pairs prior $\alpha = \text{prior} / (K - 1)$ so smoothed wins are $w_i = \sum_{j \neq i} W_{ij} + \text{prior}$ and smoothed pair counts are $\tilde{n}_{ij} = n_{ij} + 2\alpha$ (prevents divergence on undefeated/winless models and disconnected graphs).
  - Starting from constant $p_i^{(0)} = 1.0$, run synchronous MM updates:
    `p_raw[i] = w[i] / sum(n_tilde[i][j] / (p[i] + p[j]) for j != i)`, then normalize by geometric mean `g = exp(mean(log(p_raw)))`, `p_next[i] = p_raw[i] / g`.
  - Stop when `max(abs(log(p_next[i]) - log(p[i]))) < tol` (default `1e-9`) or `max_iter` reached; the latter reports `"converged": false` while still returning the best-effort centered board.
  - Map to Elo centered at `base_elo` (`1000.0`): `elo = round(base_elo + scale * log10(p[i]), 4)`, `bt_strength = round(p[i], 6)`, `win_rate = round((wins + 0.5 * ties) / matches, 4)`. The geometric-mean re-centering keeps the mean log-strength at zero, so the leaderboard stays anchored at `base_elo` regardless of model count.
  - Sort `leaderboard` deterministically by `(-elo, -win_rate, model)` and assign 1-based `rank`.
  - `bt_convergence` reports `converged`, `prior`, `tol`, `iterations` and `max_iter`.

### Operation-level error isolation

Data-level failures do not invalidate the whole case: the offending result is emitted with `"ok": false` and a stable `error_code`, sibling operations still run, and the CLI still exits `0`.

- `UNPAIRED_JUDGMENT`: a complete `AB`/`BA` counterpart is missing while `require_paired` is true (for `evaluate`/`pair_audit`). With `require_paired: false` the orphan half-rounds are returned in `unpaired_records` (canonicalized) and excluded from every statistic instead.
- `DUPLICATE_JUDGMENT`: two records share the same canonical `(prompt_id, judge_id, canon_a, canon_b, canon_order)` identity.

Structural failures (bad case shape, unknown `op`, invalid record/config types or ranges, empty `judgments`/`matches`) still raise `EvalJudgeError`, mark the case `"valid": false` and make the CLI exit `1`.

## Output Contract

```json
[{
  "name": "basic_eval",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "evaluate", "ok": true, "error_code": null, "error": null,
      "paired_results": [...], "unpaired_records": [], "judge_stats": {...},
      "aggregated_matches": [...], "inter_judge_agreement": [], "overall_agreement_rate": null,
      "bt_convergence": {"converged": true, "prior": 0.5, "tol": 1e-09, "iterations": 2, "max_iter": 10000},
      "leaderboard": [{"rank": 1, "model": "model_a", "elo": 1000.0, "bt_strength": 1.0, "matches": 2, "wins": 1, "losses": 1, "ties": 0, "win_rate": 0.5}]
    }
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
