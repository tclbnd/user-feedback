"""BLEU and ROUGE metric engine (pure Python standard library).

Implements the contracts in ``README.md``:

* Corpus BLEU (Papineni et al., 2002) with multi-reference *clipped*
  n-gram precision (the clip counts against the single reference that
  contains the most copies of each n-gram), a brevity penalty whose
  effective reference length is the closest reference length to the
  candidate (equidistant ties resolve to the shorter reference), and
  the Chen & Cherry (2014) smoothing families:

  - ``none``  : no smoothing; any zero precision zeroes the score.
  - ``floor`` : Method 1, floor zero orders at ``epsilon / total``.
  - ``add1``  : Method 2, add-one ``(m + 1) / (t + 1)``.
  - ``exp``   : Method 3, exponential decay
    ``epsilon ** order / total`` for zero-match orders.

* ROUGE-1 / ROUGE-2 (Lin, 2004) clipped n-gram overlap, ROUGE-L
  whole-segment longest common subsequence and ROUGE-Lsum, which splits
  on newlines into sentences, computes an LCS alignment per candidate
  sentence against the reference and combines the covered reference
  positions as a de-duplicated union (so repeated coverage of the same
  reference tokens across sentences is counted once).

For every ROUGE metric and sample the reference with the highest F1 is
selected (ties broken by highest recall); scores are macro-averaged over
samples.  All reported floats are rounded to 6 decimals.
"""

from collections import Counter
import math
from typing import Dict, List, Sequence, Tuple

ROUND_DIGITS = 6

BLEU_SMOOTHING = ("none", "floor", "add1", "exp")
ROUGE_METRICS = ("rouge1", "rouge2", "rougeL", "rougeLsum")


# ---------------------------------------------------------------------------
# Tokenization / n-grams
# ---------------------------------------------------------------------------

def _tokenize(text: str, lowercase: bool = False) -> List[str]:
    """Whitespace tokenization; optionally lowercase first."""
    if lowercase:
        text = text.lower()
    return text.split()


# Backwards-compatible alias for the original internal helper name.
_tok = _tokenize


def _sentence_tokens(text: str, lowercase: bool = False) -> List[List[str]]:
    """Split text on newlines and whitespace-tokenize each sentence."""
    return [_tokenize(line, lowercase) for line in text.split("\n")]


def _ngrams(tokens: Sequence[str], n: int) -> List[Tuple[str, ...]]:
    """All length-``n`` n-grams of ``tokens`` (empty when too short)."""
    return [tuple(tokens[i:i + n]) for i in range(len(tokens) - n + 1)]


# ---------------------------------------------------------------------------
# Longest common subsequence
# ---------------------------------------------------------------------------

def _lcs_length(a: Sequence[str], b: Sequence[str]) -> int:
    """Length of the longest common subsequence of token sequences."""
    if not a or not b:
        return 0
    previous = [0] * (len(b) + 1)
    for token_a in a:
        current = [0] * (len(b) + 1)
        for j, token_b in enumerate(b, start=1):
            if token_a == token_b:
                current[j] = previous[j - 1] + 1
            else:
                current[j] = max(previous[j], current[j - 1])
        previous = current
    return previous[len(b)]


def _lcs_alignment(
    a: Sequence[str], b: Sequence[str]
) -> Tuple[int, List[int], List[int]]:
    """Return ``(lcs_length, matched indices in a, matched indices in b)``.

    The index lists describe one optimal LCS alignment recovered by
    backtracking the DP table.
    """
    n, m = len(a), len(b)
    table = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        row = table[i]
        prev_row = table[i - 1]
        token_a = a[i - 1]
        for j in range(1, m + 1):
            if token_a == b[j - 1]:
                row[j] = prev_row[j - 1] + 1
            else:
                row[j] = max(prev_row[j], row[j - 1])

    matched_a: List[int] = []
    matched_b: List[int] = []
    i, j = n, m
    while i > 0 and j > 0:
        if a[i - 1] == b[j - 1]:
            matched_a.append(i - 1)
            matched_b.append(j - 1)
            i -= 1
            j -= 1
        elif table[i - 1][j] >= table[i][j - 1]:
            i -= 1
        else:
            j -= 1
    matched_a.reverse()
    matched_b.reverse()
    return table[n][m], matched_a, matched_b


def _precision_recall_f1(
    hits_precision: float,
    hits_recall: float,
    candidate_total: int,
    reference_total: int,
) -> Tuple[float, float, float]:
    """Compute P/R/F1 from separate match counts for the two sides."""
    precision = hits_precision / candidate_total if candidate_total > 0 else 0.0
    recall = hits_recall / reference_total if reference_total > 0 else 0.0
    if precision + recall > 0.0:
        f1 = 2.0 * precision * recall / (precision + recall)
    else:
        f1 = 0.0
    return precision, recall, f1


# ---------------------------------------------------------------------------
# Corpus BLEU
# ---------------------------------------------------------------------------

def _effective_reference_length(candidate_len: int, ref_lengths: Sequence[int]) -> int:
    """Pick the reference length closest to the candidate length.

    On an exact distance tie (one shorter and one longer reference at the
    same distance) the shorter reference is selected.
    """
    return min(ref_lengths, key=lambda length: (abs(length - candidate_len), length))


def _smoothed_precisions(
    matches: Sequence[int],
    totals: Sequence[int],
    max_n: int,
    smoothing: str,
    epsilon: float,
) -> List[float]:
    """Per-order smoothed precisions used by the BLEU geometric mean."""
    precisions: List[float] = []
    for order in range(1, max_n + 1):
        matched = matches[order - 1]
        total = totals[order - 1]
        if total <= 0:
            # No candidate n-grams of this order exist; smoothing cannot
            # invent them, so the order contributes a zero precision.
            precisions.append(0.0)
            continue
        if smoothing == "none":
            precision = matched / total
        elif smoothing == "floor":
            # Chen & Cherry Method 1: floor zero-match orders at epsilon/t.
            precision = matched / total if matched > 0 else epsilon / total
        elif smoothing == "add1":
            # Chen & Cherry Method 2: add-one (Laplace) smoothing.
            precision = (matched + 1) / (total + 1)
        elif smoothing == "exp":
            # Chen & Cherry Method 3: exponential decay by n-gram order.
            precision = (
                matched / total
                if matched > 0
                else (epsilon ** order) / total
            )
        else:  # pragma: no cover - guarded by caller/validation
            raise ValueError(f"unsupported smoothing: {smoothing!r}")
        precisions.append(precision)
    return precisions


def compute_bleu(
    samples: List[Dict],
    max_n: int = 4,
    smoothing: str = "none",
    epsilon: float = 0.1,
    lowercase: bool = False,
) -> Dict:
    """Compute corpus BLEU over samples with candidate/references strings."""
    if not isinstance(max_n, int) or isinstance(max_n, bool) or not (1 <= max_n <= 4):
        raise ValueError("max_n must be an integer in [1, 4]")
    if smoothing not in BLEU_SMOOTHING:
        raise ValueError(
            f"smoothing must be one of {BLEU_SMOOTHING}, got {smoothing!r}"
        )
    if (
        not isinstance(epsilon, (int, float))
        or isinstance(epsilon, bool)
        or not math.isfinite(epsilon)
        or epsilon <= 0
    ):
        raise ValueError("epsilon must be a positive finite number")
    epsilon = float(epsilon)

    matches = [0] * max_n
    totals = [0] * max_n
    candidate_length = 0
    reference_length = 0

    for sample in samples:
        candidate = _tokenize(sample["candidate"], lowercase)
        references = [_tokenize(reference, lowercase) for reference in sample["references"]]

        candidate_length += len(candidate)

        # Brevity penalty uses one effective reference per sample: the
        # length closest to the candidate, shorter on equidistant ties.
        ref_lengths = [len(ref) for ref in references]
        reference_length += _effective_reference_length(len(candidate), ref_lengths)

        # Per-reference n-gram counters for every order.  Multi-reference
        # clipping takes the largest count any SINGLE reference provides
        # for each n-gram, never the sum across references.
        ref_ngram_counters = [
            [Counter(_ngrams(ref, n)) for n in range(1, max_n + 1)]
            for ref in references
        ]

        for n in range(1, max_n + 1):
            order = n - 1
            candidate_ngrams = Counter(_ngrams(candidate, n))
            totals[order] += max(0, len(candidate) - n + 1)
            for gram, candidate_count in candidate_ngrams.items():
                max_ref_count = max(
                    (
                        ref_counters[order].get(gram, 0)
                        for ref_counters in ref_ngram_counters
                    ),
                    default=0,
                )
                matches[order] += min(candidate_count, max_ref_count)

    # Raw clipped corpus precisions reported in the output.
    raw_precisions = [
        matches[i] / totals[i] if totals[i] > 0 else 0.0 for i in range(max_n)
    ]

    # Corpus-level brevity penalty.
    if candidate_length > reference_length:
        bp = 1.0
    elif candidate_length == 0:
        bp = 0.0
    else:
        bp = math.exp(1.0 - reference_length / candidate_length)

    smoothed_precisions = _smoothed_precisions(
        matches, totals, max_n, smoothing, epsilon
    )

    if smoothing == "none":
        if any(precision <= 0.0 for precision in raw_precisions):
            score = 0.0
        else:
            geometric_mean = math.exp(
                sum(math.log(p) for p in raw_precisions) / max_n
            )
            score = bp * geometric_mean
    else:
        if any(precision <= 0.0 for precision in smoothed_precisions):
            score = 0.0
        else:
            geometric_mean = math.exp(
                sum(math.log(p) for p in smoothed_precisions) / max_n
            )
            score = bp * geometric_mean

    return {
        "op": "bleu",
        "score": round(score, ROUND_DIGITS),
        "bp": round(bp, ROUND_DIGITS),
        "precisions": [round(p, ROUND_DIGITS) for p in raw_precisions],
        "cand_len": candidate_length,
        "ref_len": reference_length,
    }


# ---------------------------------------------------------------------------
# ROUGE
# ---------------------------------------------------------------------------

def _rouge_ngram(
    candidate_tokens: Sequence[str],
    reference_tokens: Sequence[str],
    n: int,
) -> Tuple[float, float, float]:
    """ROUGE-N clipped n-gram P/R/F1 against one reference."""
    candidate_ngrams = Counter(_ngrams(candidate_tokens, n))
    reference_ngrams = Counter(_ngrams(reference_tokens, n))
    overlap = sum(
        min(count, reference_ngrams.get(gram, 0))
        for gram, count in candidate_ngrams.items()
    )
    return _precision_recall_f1(
        overlap, overlap, sum(candidate_ngrams.values()), sum(reference_ngrams.values())
    )


def _rouge_l(
    candidate_tokens: Sequence[str],
    reference_tokens: Sequence[str],
) -> Tuple[float, float, float]:
    """ROUGE-L: whole-segment LCS F1 against one reference."""
    lcs_hits = _lcs_length(candidate_tokens, reference_tokens)
    return _precision_recall_f1(
        lcs_hits, lcs_hits, len(candidate_tokens), len(reference_tokens)
    )


def _rouge_lsum(
    candidate_text: str,
    reference_text: str,
    lowercase: bool = False,
) -> Tuple[float, float, float]:
    """ROUGE-Lsum: sentence-wise joint LCS with a de-duplicated union.

    Texts are split into sentences on newlines.  Each candidate sentence
    is LCS-aligned against the full whitespace-tokenized reference; the
    candidate-side matched positions are disjoint across candidate
    sentences and are summed, while the reference-side matched positions
    are merged into a set so a reference token covered by several
    candidate sentences (e.g. a repeated word) is counted only once.
    """
    candidate_sentences = _sentence_tokens(candidate_text, lowercase)
    reference_sentences = _sentence_tokens(reference_text, lowercase)

    candidate_tokens = [token for sentence in candidate_sentences for token in sentence]
    reference_tokens = [token for sentence in reference_sentences for token in sentence]

    if not candidate_tokens or not reference_tokens:
        return 0.0, 0.0, 0.0

    candidate_matched = 0
    covered_reference_positions = set()
    for sentence in candidate_sentences:
        if not sentence:
            continue
        _, matched_candidate, matched_reference = _lcs_alignment(sentence, reference_tokens)
        candidate_matched += len(matched_candidate)
        covered_reference_positions.update(matched_reference)

    return _precision_recall_f1(
        candidate_matched,
        len(covered_reference_positions),
        len(candidate_tokens),
        len(reference_tokens),
    )


def _score_against_reference(
    metric: str,
    sample: Dict,
    reference: str,
    lowercase: bool,
) -> Tuple[float, float, float]:
    candidate_text = sample["candidate"]
    if metric == "rouge1":
        return _rouge_ngram(
            _tokenize(candidate_text, lowercase),
            _tokenize(reference, lowercase),
            1,
        )
    if metric == "rouge2":
        return _rouge_ngram(
            _tokenize(candidate_text, lowercase),
            _tokenize(reference, lowercase),
            2,
        )
    if metric == "rougeL":
        return _rouge_l(
            _tokenize(candidate_text, lowercase),
            _tokenize(reference, lowercase),
        )
    if metric == "rougeLsum":
        return _rouge_lsum(candidate_text, reference, lowercase)
    raise ValueError(f"unsupported rouge metric: {metric!r}")  # pragma: no cover


def compute_rouge(
    samples: List[Dict],
    metrics: Sequence[str],
    lowercase: bool = False,
) -> Dict:
    """Compute requested ROUGE metrics with per-reference best-F1 selection.

    For every sample and metric each reference is scored independently;
    the reference with the highest F1 is kept (ties broken by highest
    recall).  Per-sample P/R/F1 are then macro-averaged over samples.
    """
    metrics = list(metrics)
    if not metrics or any(metric not in ROUGE_METRICS for metric in metrics):
        raise ValueError(
            f"metrics must be a non-empty subset of {ROUGE_METRICS}, got {metrics!r}"
        )

    scores: Dict[str, Dict[str, float]] = {}
    for metric in metrics:
        per_sample_scores: List[Tuple[float, float, float]] = []
        for sample in samples:
            reference_scores = [
                _score_against_reference(metric, sample, reference, lowercase)
                for reference in sample["references"]
            ]
            # Highest F1 first; on equal F1 prefer the higher recall.
            best = max(reference_scores, key=lambda score: (score[2], score[1]))
            per_sample_scores.append(best)

        sample_count = len(per_sample_scores)
        scores[metric] = {
            "precision": round(
                sum(score[0] for score in per_sample_scores) / sample_count,
                ROUND_DIGITS,
            ),
            "recall": round(
                sum(score[1] for score in per_sample_scores) / sample_count,
                ROUND_DIGITS,
            ),
            "f1": round(
                sum(score[2] for score in per_sample_scores) / sample_count,
                ROUND_DIGITS,
            ),
        }

    return {"op": "rouge", "scores": scores}


# ---------------------------------------------------------------------------
# Operation dispatch
# ---------------------------------------------------------------------------

def run_operations(operations: List[Dict]) -> List[Dict]:
    """Run a list of operation objects and return result reports."""
    results: List[Dict] = []
    for item in operations:
        op = item["op"]
        if op == "bleu":
            results.append(
                compute_bleu(
                    item["samples"],
                    max_n=item.get("max_n", 4),
                    smoothing=item.get("smoothing", "none"),
                    epsilon=item.get("epsilon", 0.1),
                    lowercase=item.get("lowercase", False),
                )
            )
        elif op == "rouge":
            results.append(
                compute_rouge(
                    item["samples"],
                    metrics=item["metrics"],
                    lowercase=item.get("lowercase", False),
                )
            )
        else:
            raise ValueError(f"unsupported op: {op!r}")
    return results
