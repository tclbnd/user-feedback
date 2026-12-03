# evalstat

Zero-dependency Python 3.9 model evaluation benchmark scoring engine for exact/normalized text matching, overflow-safe unbiased combinatorial `Pass@k`, multi-label Micro/Macro/Weighted F1, Cohen's Kappa, and Expected/Maximum Calibration Error (ECE/MCE).

## Layout

- `evalstat/__init__.py`, `evalstat/text_metrics.py`, `evalstat/classification.py`: Exports `EvalStatError`, `normalize_answer`, `evaluate_text_match`, `compute_pass_at_k`, `evaluate_pass_at_k`, `evaluate_multilabel_f1`, `evaluate_cohens_kappa`, `evaluate_calibration`, `evaluate_case`.
- `eval_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_eval.json`, `strict_eval.json`); `tests/test_evalstat.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B eval_check.py fixtures/basic_eval.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional non-empty `str`, defaults to file stem).
- `operations` (non-empty `list[dict]`): each item specifies an `"op"` in `("text_match", "pass_at_k", "multilabel_f1", "cohens_kappa", "calibration")`.

## Global Validation & Precision Rules

- All integer fields reject booleans (`isinstance(v, bool)` raises `EvalStatError`) and floats.
- All numeric probability/confidence fields reject booleans, `NaN`, and `Inf`.
- All floating-point output metrics are rounded to 6 decimal places via `round(value, 6)`. Aggregated averages (e.g., `Pass@k` across problems, Macro/Weighted F1, ECE/MCE) are computed from unrounded intermediate values and rounded at output.

## Operations Contract

### 1. `text_match`
Input fields:
- `op`: `"text_match"`
- `samples`: non-empty `list[dict]`, each containing:
  - `id` (optional non-empty `str`, defaults to `"s0"`, `"s1"`, ...; unique within the operation).
  - `prediction` (`str`).
  - `references` (non-empty `list[str]`).

Normalization (`normalize_answer(text)`), applied strictly in this order:
1. Lowercase (`text.lower()`).
2. Remove every ASCII punctuation character (`ch in string.punctuation`).
3. Remove standalone English articles `a`, `an`, `the` using word-boundary regex `r"\b(a|an|the)\b"` replaced with `" "` (preserving words like `apple`, `theater`, `banana`).
4. Collapse consecutive whitespace and strip leading/trailing whitespace (`" ".join(s.split())`).

Matching:
- `exact_match` (`bool`): `prediction in references` (any reference matches verbatim).
- `normalized_match` (`bool`): `normalize_answer(prediction) in {normalize_answer(r) for r in references}`.

### 2. `pass_at_k`
Input fields:
- `op`: `"pass_at_k"`
- `k_values`: non-empty `list[int]` of distinct positive integers (`k >= 1`, rejects `bool` and duplicates).
- `problems`: non-empty `list[dict]`, each containing:
  - `id` (optional non-empty `str`, defaults to `"p0"`, `"p1"`, ...; unique within the operation).
  - `n` (strict `int >= 1`): total generated samples.
  - `c` (strict `int`, `0 <= c <= n`): passing samples.
- Cross-check: every `k` in `k_values` MUST satisfy `1 <= k <= n` for every problem (if `k > n` for any problem, raise `EvalStatError`).

Unbiased combinatorial formula (`compute_pass_at_k(n, c, k)`):
- If `n - c < k`: return `1.0`.
- Otherwise: compute `1 - comb(n - c, k) / comb(n, k)` using exact integer combinatorics (`math.comb` + `fractions.Fraction(den - num, den)` converted to `float`) so arbitrarily large `n` (e.g., `n = 2000, k = 500`, where `comb(n, k) > 1e308`) never overflows IEEE 754 float division.
- `pass_at_k` maps sorted `str(k)` keys (sorted by integer `k`) to the rounded arithmetic mean across all problems; `per_problem[*].scores` maps sorted `str(k)` keys to each problem's rounded score.

### 3. `multilabel_f1`
Input fields:
- `op`: `"multilabel_f1"`
- `labels`: optional `null` or `list[str]` of distinct non-empty strings. If provided, every label in `y_true` and `y_pred` MUST appear in `labels` (unknown labels raise `EvalStatError`). If omitted or `null`, the evaluated label set is the union of all labels appearing in `y_true` and `y_pred`.
- `samples`: non-empty `list[dict]`, each with `y_true: list[str]` and `y_pred: list[str]` (elements are non-empty `str`, deduplicated per sample).

Rules:
- Evaluated label list `L` is sorted lexicographically.
- Per label `l in L`: `tp`, `fp`, `fn`, `support = tp + fn`; `precision = tp / (tp + fp)` (else `0.0`), `recall = tp / (tp + fn)` (else `0.0`), `f1 = 2 * tp / (2 * tp + fp + fn)` (else `0.0`) (`zero_division = 0.0`).
- `micro_precision`, `micro_recall`, `micro_f1`: computed from global sums `TP = sum(tp)`, `FP = sum(fp)`, `FN = sum(fn)` (denominator `0` yields `0.0`).
- `macro_f1`: arithmetic mean of per-label `f1` across `L` (`0.0` if `L` is empty).
- `weighted_f1`: `sum(support_l * f1_l) / sum(support_l)` across `L` (`0.0` if total support is `0`).

### 4. `cohens_kappa`
Input fields:
- `op`: `"cohens_kappa"`
- `rater_a`, `rater_b`: non-empty `list[str]` of equal length `N >= 1`, elements are non-empty strings.

Rules:
- `categories = sorted(set(rater_a) | set(rater_b))`.
- `agree = sum(a == b for a, b in zip(rater_a, rater_b))`, `sum_prod = sum(count_a[c] * count_b[c] for c in categories)`.
- `observed_agreement = agree / N`, `expected_agreement = sum_prod / (N * N)`.
- Degenerate boundary: when `sum_prod == N * N` (equivalently `p_e == 1.0`, which occurs only when both raters assign the exact same single constant label to every item), do NOT divide by zero — define `kappa = 1.0`.
- Otherwise: `kappa = float(Fraction(N * agree - sum_prod, N * N - sum_prod))`.

### 5. `calibration`
Input fields:
- `op`: `"calibration"`
- `num_bins`: optional strict `int >= 1` (default `10`, rejects `bool`).
- `predictions`: non-empty `list[dict]`, each with `confidence` (finite number in `[0.0, 1.0]`, rejects `bool`) and `correct` (strict `bool`).

Equal-width binning (`M = num_bins`):
- Bin `0` (`b = 1`): closed interval `[0.0, 1 / M]`.
- Bins `1 .. M - 1` (`b = 2 .. M`): half-open interval `((b - 1) / M, b / M]`.
- Empty bins (`count == 0`) have `avg_confidence: null`, `accuracy: null`, `gap: null`, contribute zero weight to ECE, and are excluded from MCE.
- For each non-empty bin `m`: `avg_confidence = sum(conf) / count`, `accuracy = sum(correct) / count`, `gap = abs(accuracy - avg_confidence)`.
- `ece = sum((count_m / N) * gap_m)` over non-empty bins; `mce = max(gap_m)` over non-empty bins.

## Output Contract

```json
[{
  "name": "basic_eval",
  "valid": true,
  "error": null,
  "results": [
    {"op": "text_match", "sample_count": 2, "exact_match_count": 1, "normalized_match_count": 2, "exact_match": 0.5, "normalized_match": 1.0, "per_sample": [{"id": "s0", "exact_match": true, "normalized_match": true, "normalized_prediction": "paris"}]},
    {"op": "pass_at_k", "problem_count": 1, "pass_at_k": {"1": 0.4}, "per_problem": [{"id": "p0", "n": 5, "c": 2, "scores": {"1": 0.4}}]}
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
