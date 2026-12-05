"""BLEU and ROUGE evaluation metrics engine.

Pure Python 3.9+ standard library implementation.

* Corpus BLEU follows Papineni et al. (2002): multi-reference modified
  precision with per-ngram *maximum* reference count clipping, and the
  brevity penalty built from the effective reference length (the reference
  whose length is closest to the candidate; ties go to the shorter one).
  Chen & Cherry (2014) smoothing is supported via ``none`` / ``floor``
  (Method 1) / ``add1`` (Method 2) / ``exp`` (Method 3).
* ROUGE follows Lin (2004): ROUGE-1/ROUGE-2 count-overlap precision/recall,
  ROUGE-L whole-sequence LCS, and ROUGE-Lsum sentence-wise joint LCS where
  texts are split on newlines.  For every metric each sample is scored
  against every reference and the reference with the highest F1 (ties are
  broken by highest recall) is selected; sample scores are macro-averaged.

Tokenization is whitespace based (``str.split``); ``rougeLsum`` additionally
distinguishes sentences by newline.  When ``lowercase`` is true all tokens
are lower-cased first.
"""

from collections import Counter
import math
from typing import Dict, List, Optional, Sequence, Tuple

# A token is a whitespace-delimited string; an n-gram is a tuple of tokens.
Token = str
Ngram = Tuple[Token, ...]
ScoreDict = Dict[str, float]


# ---------------------------------------------------------------------------
# Tokenization / n-gram helpers
# ---------------------------------------------------------------------------

def tokenize(text: str, lowercase: bool = False) -> List[Token]:
    """Split ``text`` on whitespace, optionally lower-casing it first."""
    if lowercase:
        text = text.lower()
    return text.split()


def split_sentences(text: str, lowercase: bool = False) -> List[List[Token]]:
    """Split ``text`` into newline-delimited sentences and tokenize each."""
    return [tokenize(sentence, lowercase) for sentence in text.split("\n")]


def ngrams(tokens: Sequence[Token], n: int) -> List[Ngram]:
    """Return the list of all length-``n`` n-grams of ``tokens``."""
    return [tuple(tokens[i : i + n]) for i in range(len(tokens) - n + 1)]


def ngram_counter(tokens: Sequence[Token], n: int) -> Counter:
    """Count n-gram occurrences in ``tokens``."""
    return Counter(ngrams(tokens, n))


# Backwards-compatible aliases for the original module-internal helpers.
_tok = tokenize
_ngrams = ngrams


def lcs_length(left: Sequence[Token], right: Sequence[Token]) -> int:
    """Length of the longest common subsequence of two token sequences.

    Standard O(len(left) * len(right)) dynamic program with rolling rows.
    """
    if not left or not right:
        return 0
    previous = [0] * (len(right) + 1)
    for left_token in left:
        current = [0] * (len(right) + 1)
        for j, right_token in enumerate(right, start=1):
            if left_token == right_token:
                current[j] = previous[j - 1] + 1
            else:
                current[j] = max(previous[j], current[j - 1])
        previous = current
    return previous[len(right)]


def prf_from_matches(matches: float, pred_total: int, ref_total: int) -> ScoreDict:
    """Build precision/recall/F1 from matched counts and sequence lengths."""
    precision = matches / pred_total if pred_total > 0 else 0.0
    recall = matches / ref_total if ref_total > 0 else 0.0
    f1 = (
        2.0 * precision * recall / (precision + recall)
        if precision + recall > 0.0
        else 0.0
    )
    return {"precision": precision, "recall": recall, "f1": f1}


def round_score_dict(scores: ScoreDict, digits: int = 6) -> ScoreDict:
    """Round every float value of a score mapping to ``digits`` places."""
    return {key: round(value, digits) for key, value in scores.items()}


# ---------------------------------------------------------------------------
# Corpus BLEU (Papineni et al. 2002 + Chen & Cherry 2014 smoothing)
# ---------------------------------------------------------------------------

def effective_reference_length(candidate_len: int, ref_lengths: Sequence[int]) -> int:
    """Pick the reference length closest to the candidate length.

    On an equal distance the shorter reference length wins
    (Papineni et al. 2002 tie rule).
    """
    return min(ref_lengths, key=lambda ref_len: (abs(ref_len - candidate_len), ref_len))


def smooth_precisions(
    precisions: Sequence[float],
    matches: Sequence[int],
    totals: Sequence[int],
    method: str,
    epsilon: float,
) -> List[float]:
    """Apply Chen & Cherry (2014) smoothing to corpus precisions.

    ``none`` leaves the raw precisions untouched.
    ``floor`` (Method 1) replaces every zero precision with ``epsilon``
    (default 0.1; the SacreBLEU ``floor`` behaviour).
    ``add1`` (Method 2) is Laplace add-one smoothing on counts:
    ``(m_n + 1) / (M_n + 1)`` for every order.
    ``exp`` (Method 3) replaces a zero precision at order ``n`` (1-based)
    with the exponential decay ``exp(-n)``; positive precisions are kept.
    """
    smoothed = list(precisions)
    if method == "none":
        return smoothed
    if method == "floor":
        return [p if p > 0.0 else float(epsilon) for p in smoothed]
    if method == "add1":
        return [
            (matches[i] + 1.0) / (totals[i] + 1.0)
            for i in range(len(precisions))
        ]
    if method == "exp":
        return [
            p if p > 0.0 else math.exp(-(order + 1))
            for order, p in enumerate(smoothed)
        ]
    raise ValueError(f"unsupported smoothing method: {method!r}")


def compute_bleu(
    samples: Sequence[dict],
    max_n: int = 4,
    smoothing: str = "none",
    epsilon: float = 0.1,
    lowercase: bool = False,
) -> dict:
    """Compute corpus BLEU over ``samples``.

    Each sample is ``{"candidate": str, "references": list[str]}``.
    Returns the contract report with ``score``, ``bp``, raw
    ``precisions`` (orders 1..``max_n``), ``cand_len`` and ``ref_len``.
    """
    matches = [0] * max_n
    totals = [0] * max_n
    cand_len = 0
    ref_len = 0

    for sample in samples:
        candidate = tokenize(sample["candidate"], lowercase)
        references = [tokenize(ref, lowercase) for ref in sample["references"]]
        cand_len += len(candidate)

        # Effective reference length for the brevity penalty: closest length,
        # ties broken by the shorter reference.
        ref_len += effective_reference_length(
            len(candidate), [len(ref) for ref in references]
        )

        for n in range(1, max_n + 1):
            cand_ngrams = ngram_counter(candidate, n)
            # Per-reference n-gram counters; clipping uses the MAXIMUM count
            # any single reference provides for each n-gram (never the sum
            # across references).
            ref_counters = [ngram_counter(ref, n) for ref in references]
            clipped = 0
            for ngram, cand_count in cand_ngrams.items():
                max_ref_count = max(
                    (counter.get(ngram, 0) for counter in ref_counters),
                    default=0,
                )
                clipped += min(cand_count, max_ref_count)
            matches[n - 1] += clipped
            totals[n - 1] += sum(cand_ngrams.values())

    precisions = [
        matches[i] / totals[i] if totals[i] > 0 else 0.0
        for i in range(max_n)
    ]

    # Papineni brevity penalty over corpus lengths.
    if cand_len == 0:
        bp = 0.0
    elif cand_len >= ref_len:
        bp = 1.0
    else:
        bp = math.exp(1.0 - ref_len / cand_len)

    smoothed = smooth_precisions(
        precisions, matches, totals, smoothing, epsilon
    )
    if any(p <= 0.0 for p in smoothed):
        score = 0.0
    else:
        log_mean = sum(math.log(p) for p in smoothed) / max_n
        score = bp * math.exp(log_mean)

    return {
        "op": "bleu",
        "score": round(score, 6),
        "bp": round(bp, 6),
        # Report the raw (unsmoothed) modified precisions, matching the
        # standard BLEU output contract / SacreBLEU ``precisions`` field.
        "precisions": [round(p, 6) for p in precisions],
        "cand_len": cand_len,
        "ref_len": ref_len,
    }


# ---------------------------------------------------------------------------
# ROUGE (Lin 2004)
# ---------------------------------------------------------------------------

def rouge_ngram(candidate_tokens: Sequence[Token],
                reference_tokens: Sequence[Token], n: int) -> ScoreDict:
    """ROUGE-N precision/recall/F1 with clipped count overlap."""
    candidate_ngrams = ngram_counter(candidate_tokens, n)
    reference_ngrams = ngram_counter(reference_tokens, n)
    overlap = sum(
        min(count, reference_ngrams.get(ngram, 0))
        for ngram, count in candidate_ngrams.items()
    )
    return prf_from_matches(
        overlap,
        sum(candidate_ngrams.values()),
        sum(reference_ngrams.values()),
    )


def rouge_l(candidate_tokens: Sequence[Token],
            reference_tokens: Sequence[Token]) -> ScoreDict:
    """ROUGE-L over the whole token sequences using LCS."""
    lcs = lcs_length(candidate_tokens, reference_tokens)
    return prf_from_matches(
        lcs, len(candidate_tokens), len(reference_tokens)
    )


def rouge_lsum(candidate_text: str, reference_text: str,
               lowercase: bool = False) -> ScoreDict:
    """ROUGE-Lsum: sentence-wise joint LCS.

    Candidate and reference are split into sentences on newlines and each
    sentence is whitespace-tokenized.  Coverage is accumulated per sentence
    against the *joint* (concatenated, order-preserving) token sequence of
    the other side:

    * the precision numerator sums ``LCS(candidate_sentence, all_reference
      tokens)`` over candidate sentences;
    * the recall numerator sums ``LCS(reference_sentence, all_candidate
      tokens)`` over reference sentences.

    Each side's numerator is bounded by its own total token count, so both
    precision and recall stay within ``[0, 1]``.  LCS matching positions
    are counted once per comparison (no double counting of a matched
    position inside an LCS).  When neither text contains a newline this
    reduces to whole-sequence ROUGE-L.
    """
    candidate_sentences = split_sentences(candidate_text, lowercase)
    reference_sentences = split_sentences(reference_text, lowercase)
    candidate_flat = [token for sentence in candidate_sentences for token in sentence]
    reference_flat = [token for sentence in reference_sentences for token in sentence]

    precision_matches = sum(
        lcs_length(sentence, reference_flat)
        for sentence in candidate_sentences
    )
    recall_matches = sum(
        lcs_length(sentence, candidate_flat)
        for sentence in reference_sentences
    )

    precision = (
        precision_matches / len(candidate_flat) if candidate_flat else 0.0
    )
    recall = (
        recall_matches / len(reference_flat) if reference_flat else 0.0
    )
    f1 = (
        2.0 * precision * recall / (precision + recall)
        if precision + recall > 0.0
        else 0.0
    )
    return {"precision": precision, "recall": recall, "f1": f1}


def _score_rouge_metric(metric: str, candidate: str, reference: str,
                        lowercase: bool) -> ScoreDict:
    """Score one metric for one candidate/reference pair."""
    if metric == "rouge1":
        return rouge_ngram(tokenize(candidate, lowercase),
                            tokenize(reference, lowercase), 1)
    if metric == "rouge2":
        return rouge_ngram(tokenize(candidate, lowercase),
                           tokenize(reference, lowercase), 2)
    if metric == "rougeL":
        return rouge_l(tokenize(candidate, lowercase),
                       tokenize(reference, lowercase))
    if metric == "rougeLsum":
        return rouge_lsum(candidate, reference, lowercase)
    raise ValueError(f"unsupported rouge metric: {metric!r}")


def compute_rouge(samples: Sequence[dict], metrics: Sequence[str],
                   lowercase: bool = False) -> dict:
    """Compute macro-averaged ROUGE scores for the requested metrics.

    For every metric and sample, all references are scored independently and
    the reference with the highest F1 is selected (ties broken by highest
    recall).  Per-sample precision/recall/F1 are then macro-averaged across
    samples.  The ``scores`` mapping keeps the requested metric order.
    """
    scores: Dict[str, ScoreDict] = {}
    for metric in metrics:
        sample_scores: List[ScoreDict] = []
        for sample in samples:
            candidate = sample["candidate"]
            best: Optional[ScoreDict] = None
            best_key: Optional[Tuple[float, float]] = None
            for reference in sample["references"]:
                result = _score_rouge_metric(metric, candidate, reference, lowercase)
                # Lexicographic selection: max F1, then max recall.
                key = (result["f1"], result["recall"])
                if best_key is None or key > best_key:
                    best = result
                    best_key = key
            assert best is not None  # schema guarantees a non-empty ref list
            sample_scores.append(best)  # type: ignore[arg-type]

        n_samples = len(sample_scores)
        scores[metric] = round_score_dict({
            "precision": sum(s["precision"] for s in sample_scores) / n_samples,
            "recall": sum(s["recall"] for s in sample_scores) / n_samples,
            "f1": sum(s["f1"] for s in sample_scores) / n_samples,
        })

    return {"op": "rouge", "scores": scores}


# ---------------------------------------------------------------------------
# Operation dispatch (used by rougebleu_check.py)
# ---------------------------------------------------------------------------

def run_operations(operations: Sequence[dict]) -> List[dict]:
    """Run a list of validated operation payloads and return reports."""
    results: List[dict] = []
    for item in operations:
        op = item["op"]
        if op == "bleu":
            results.append(compute_bleu(
                item["samples"],
                max_n=item.get("max_n", 4),
                smoothing=item.get("smoothing", "none"),
                epsilon=item.get("epsilon", 0.1),
                lowercase=item.get("lowercase", False),
            ))
        elif op == "rouge":
            results.append(compute_rouge(
                item["samples"],
                metrics=item["metrics"],
                lowercase=item.get("lowercase", False),
            ))
        else:
            raise ValueError(f"unsupported op: {op}")
    return results

