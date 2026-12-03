"""Text matching and unbiased combinatorial Pass@k estimators."""
import math
import re
import string
from fractions import Fraction


class EvalStatError(ValueError):
    """Raised when evaluation inputs violate schema or domain rules."""


_ARTICLE_RE = re.compile(r"\b(a|an|the)\b")


def _ensure_strict_int(value, field):
    """Reject booleans and floats; only genuine ``int`` values are accepted."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise EvalStatError(f"{field} must be a strict integer")
    return value


def _ensure_finite_number(value, field):
    """Reject booleans, NaN and Inf; accept real ``int``/``float`` numbers."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EvalStatError(f"{field} must be a finite number")
    if not math.isfinite(value):
        raise EvalStatError(f"{field} must be finite (NaN/Inf not allowed)")
    return value


def _ensure_non_empty_str(value, field):
    if not isinstance(value, str) or not value:
        raise EvalStatError(f"{field} must be a non-empty string")
    return value


def normalize_answer(text):
    """Normalize a text answer.

    Steps, applied strictly in order:
      1. lowercase;
      2. remove every ASCII punctuation character;
      3. replace standalone English articles (``a``/``an``/``the``) with a
         space, preserving words such as ``apple`` or ``theater``;
      4. collapse consecutive whitespace and strip the ends.
    """
    if not isinstance(text, str):
        raise EvalStatError("normalize_answer expects a string")
    lowered = text.lower()
    no_punct = "".join(ch for ch in lowered if ch not in string.punctuation)
    no_articles = _ARTICLE_RE.sub(" ", no_punct)
    return " ".join(no_articles.split())


def evaluate_text_match(op):
    if not isinstance(op, dict):
        raise EvalStatError("text_match operation must be an object")
    samples = op.get("samples")
    if not isinstance(samples, list) or not samples:
        raise EvalStatError("text_match samples must be a non-empty list")

    per_sample = []
    em_cnt = 0
    nm_cnt = 0
    seen_ids = set()
    for idx, item in enumerate(samples):
        if not isinstance(item, dict):
            raise EvalStatError("each text_match sample must be an object")
        sid = item.get("id", f"s{idx}")
        _ensure_non_empty_str(sid, "text_match sample id")
        if sid in seen_ids:
            raise EvalStatError(f"duplicate text_match sample id: {sid}")
        seen_ids.add(sid)

        pred = item.get("prediction")
        refs = item.get("references")
        if not isinstance(pred, str):
            raise EvalStatError("text_match prediction must be a string")
        if not isinstance(refs, list) or not refs:
            raise EvalStatError("text_match references must be a non-empty list")
        if any(not isinstance(r, str) for r in refs):
            raise EvalStatError("every reference must be a string")

        em = pred in refs
        norm_pred = normalize_answer(pred)
        norm_refs = {normalize_answer(r) for r in refs}
        nm = norm_pred in norm_refs
        if em:
            em_cnt += 1
        if nm:
            nm_cnt += 1
        per_sample.append({
            "id": sid,
            "exact_match": em,
            "normalized_match": nm,
            "normalized_prediction": norm_pred,
        })

    n = len(samples)
    return {
        "op": "text_match",
        "sample_count": n,
        "exact_match_count": em_cnt,
        "normalized_match_count": nm_cnt,
        "exact_match": round(em_cnt / n, 6),
        "normalized_match": round(nm_cnt / n, 6),
        "per_sample": per_sample,
    }


def compute_pass_at_k(n, c, k):
    """Unbiased Pass@k via exact integer combinatorics.

    Returns ``1.0`` when fewer than ``k`` samples fail (``n - c < k``),
    otherwise ``1 - C(n - c, k) / C(n, k)`` computed with :class:`Fraction`
    so arbitrarily large sample counts never overflow IEEE 754 division.
    """
    _ensure_strict_int(n, "n")
    _ensure_strict_int(c, "c")
    _ensure_strict_int(k, "k")
    if n < 1:
        raise EvalStatError("n must be >= 1")
    if c < 0 or c > n:
        raise EvalStatError("c must satisfy 0 <= c <= n")
    if k < 1:
        raise EvalStatError("k must be >= 1")
    if k > n:
        raise EvalStatError("k must satisfy k <= n")

    if n - c < k:
        return 1.0
    denominator = math.comb(n, k)
    numerator = math.comb(n - c, k)
    return float(Fraction(denominator - numerator, denominator))


def evaluate_pass_at_k(op):
    if not isinstance(op, dict):
        raise EvalStatError("pass_at_k operation must be an object")
    raw_k = op.get("k_values")
    if not isinstance(raw_k, list) or not raw_k:
        raise EvalStatError("k_values must be a non-empty list")
    k_values = []
    seen_k = set()
    for k in raw_k:
        _ensure_strict_int(k, "k value")
        if k < 1:
            raise EvalStatError("every k must be a positive integer")
        if k in seen_k:
            raise EvalStatError(f"duplicate k value: {k}")
        seen_k.add(k)
        k_values.append(k)
    k_values = sorted(k_values)

    problems = op.get("problems")
    if not isinstance(problems, list) or not problems:
        raise EvalStatError("pass_at_k problems must be a non-empty list")

    per_problem = []
    totals = {k: 0.0 for k in k_values}
    seen_ids = set()
    for idx, prob in enumerate(problems):
        if not isinstance(prob, dict):
            raise EvalStatError("each pass_at_k problem must be an object")
        pid = prob.get("id", f"p{idx}")
        _ensure_non_empty_str(pid, "pass_at_k problem id")
        if pid in seen_ids:
            raise EvalStatError(f"duplicate pass_at_k problem id: {pid}")
        seen_ids.add(pid)

        n = _ensure_strict_int(prob.get("n"), "n")
        c = _ensure_strict_int(prob.get("c"), "c")
        if n < 1:
            raise EvalStatError("n must be >= 1")
        if c < 0 or c > n:
            raise EvalStatError("c must satisfy 0 <= c <= n")
        for k in k_values:
            if k > n:
                raise EvalStatError(
                    f"k={k} exceeds n={n} for problem {pid!r}"
                )

        scores = {}
        for k in k_values:
            val = compute_pass_at_k(n, c, k)
            totals[k] += val
            scores[str(k)] = round(val, 6)
        per_problem.append({"id": pid, "n": n, "c": c, "scores": scores})

    m = len(problems)
    return {
        "op": "pass_at_k",
        "problem_count": m,
        "pass_at_k": {str(k): round(totals[k] / m, 6) for k in k_values},
        "per_problem": per_problem,
    }
