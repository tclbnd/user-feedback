"""Standard Corpus BLEU (Papineni et al. 2002) and ROUGE (Lin 2004).

BLEU uses multi-reference clipped n-gram counts, the closest reference
length (shorter on ties) for the brevity penalty, and Chen & Cherry 2014
smoothing (floor = method 1, add1 = method 2, exp = method 3).

ROUGE-1/2 use clipped n-gram overlap; ROUGE-L uses the whole-segment LCS;
ROUGE-Lsum uses the sentence-wise union LCS that de-duplicates reference
token usage across candidate sentences.  Each ROUGE metric independently
picks the reference yielding the highest F1 (recall breaks ties) and the
per-sample scores are macro-averaged over the corpus.
"""

from collections import Counter
import math


def _tok(s, lowercase):
    """Whitespace tokenizer with optional lower-casing."""
    return (s.lower() if lowercase else s).split()


def _ngrams(tokens, n):
    return [tuple(tokens[i : i + n]) for i in range(len(tokens) - n + 1)]


def _effective_ref_len(cand_len, ref_lens):
    """Closest reference length; on equal distance pick the shorter one."""
    return min(ref_lens, key=lambda r: (abs(cand_len - r), r))


def _smoothed_precisions(matches, totals, smoothing, epsilon):
    """Corpus clipped precisions with Chen & Cherry 2014 smoothing."""
    precs = []
    for i, (match, total) in enumerate(zip(matches, totals)):
        if smoothing == "floor":
            # Method 1 (Add-epsilon): zero n-gram precision becomes epsilon.
            precs.append(match / total if match > 0 else epsilon)
        elif smoothing == "add1":
            # Method 2 (Add-k with k=1): shift every count by one.
            precs.append((match + 1) / (total + 1))
        elif smoothing == "exp":
            # Method 3 (NIST/sacrebleu exponential): a missing ngram gets an
            # effective clipped count of 1 / 2**i (i is zero-based), so the
            # smoothed precision still divides by the candidate ngram total.
            if match > 0:
                precs.append(match / total)
            elif total > 0:
                precs.append((1.0 / (2 ** i)) / total)
            else:
                precs.append(0.0)
        else:
            # "none": no smoothing, a zero precision zeroes BLEU.
            precs.append(match / total if total > 0 else 0.0)
    return precs


def compute_bleu(samples, max_n=4, smoothing="none", epsilon=0.1, lowercase=False):
    matches = [0] * max_n
    totals = [0] * max_n
    cand_len = 0
    ref_len = 0
    for s in samples:
        cand = _tok(s["candidate"], lowercase)
        refs = [_tok(r, lowercase) for r in s["references"]]

        cand_len += len(cand)
        ref_len += _effective_ref_len(len(cand), [len(r) for r in refs])

        for n in range(1, max_n + 1):
            cand_ng = Counter(_ngrams(cand, n))
            # Multi-reference clipping: keep the largest per-reference count.
            max_ref_ng = Counter()
            for ref in refs:
                ref_ng = Counter(_ngrams(ref, n))
                for gram, count in ref_ng.items():
                    if count > max_ref_ng[gram]:
                        max_ref_ng[gram] = count
            clipped = sum(min(count, max_ref_ng[gram]) for gram, count in cand_ng.items())
            matches[n - 1] += clipped
            totals[n - 1] += max(0, len(cand) - n + 1)

    if cand_len == 0:
        bp = 0.0
    elif cand_len > ref_len:
        bp = 1.0
    else:
        bp = math.exp(1.0 - ref_len / cand_len)

    precs = _smoothed_precisions(matches, totals, smoothing, epsilon)

    if any(p <= 0.0 for p in precs):
        score = 0.0
    else:
        score = bp * math.exp(sum(math.log(p) for p in precs) / max_n)

    return {
        "op": "bleu",
        "score": round(score, 6),
        "bp": round(bp, 6),
        "precisions": [round(p, 6) for p in precs],
        "cand_len": cand_len,
        "ref_len": ref_len,
    }


def _f1(numerator, cand_size, ref_size):
    precision = numerator / cand_size if cand_size > 0 else 0.0
    recall = numerator / ref_size if ref_size > 0 else 0.0
    if precision > 0.0 and recall > 0.0:
        f1 = 2.0 * precision * recall / (precision + recall)
    else:
        f1 = 0.0
    return precision, recall, f1


def _lcs_table(a, b):
    """Dynamic-programming table of LCS lengths (a on rows, b on cols)."""
    rows, cols = len(a), len(b)
    table = [[0] * (cols + 1) for _ in range(rows + 1)]
    for i in range(1, rows + 1):
        ai = a[i - 1]
        prev_row = table[i - 1]
        cur_row = table[i]
        for j in range(1, cols + 1):
            if ai == b[j - 1]:
                cur_row[j] = prev_row[j - 1] + 1
            else:
                cur_row[j] = max(prev_row[j], cur_row[j - 1])
    return table


def _lcs_len(a, b):
    return _lcs_table(a, b)[-1][-1]


def _union_lcs(cand_sents, ref):
    """Union LCS size: each reference token matches at most one candidate token.

    Lin 2004's summary-level LCS: back-trace the LCS of every candidate
    sentence against the reference and mark matched reference positions so
    later sentences cannot claim the same reference token again.
    """
    used = [False] * len(ref)
    union = 0
    for sent in cand_sents:
        if not sent:
            continue
        table = _lcs_table(sent, ref)
        i, j = len(sent), len(ref)
        while i > 0 and j > 0:
            if sent[i - 1] == ref[j - 1] and not used[j - 1]:
                used[j - 1] = True
                union += 1
                i -= 1
                j -= 1
            elif table[i - 1][j] >= table[i][j - 1]:
                i -= 1
            else:
                j -= 1
    return union


def _ngram_score(cand, ref, n):
    cand_ng = Counter(_ngrams(cand, n))
    ref_ng = Counter(_ngrams(ref, n))
    overlap = sum(min(count, ref_ng[gram]) for gram, count in cand_ng.items())
    return _f1(overlap, sum(cand_ng.values()), sum(ref_ng.values()))


def _rouge_l_score(cand, ref):
    return _f1(_lcs_len(cand, ref), len(cand), len(ref))


def _split_sentences(text, lowercase):
    # Newline-separated sentences; blank lines contribute no tokens.
    return [_tok(line, lowercase) for line in text.split("\n") if line.strip()]


def _rouge_lsum_score(cand_sents, ref_sents):
    """Sentence-wise union LCS, aggregated over all sentence pairs."""
    numerator = 0
    cand_size = 0
    ref_size = 0
    for ref in ref_sents:
        numerator += _union_lcs(cand_sents, ref)
        ref_size += len(ref)
    for cand in cand_sents:
        cand_size += len(cand)
    return _f1(numerator, cand_size, ref_size)


def compute_rouge(samples, metrics, lowercase=False):
    per_metric = {m: {"p": [], "r": [], "f": []} for m in metrics}
    for s in samples:
        cand_tokens = _tok(s["candidate"], lowercase)
        ref_tokens = [_tok(r, lowercase) for r in s["references"]]
        cand_sents = _split_sentences(s["candidate"], lowercase)
        ref_sents = [_split_sentences(r, lowercase) for r in s["references"]]

        for m in metrics:
            best = None
            best_key = None
            for idx, ref in enumerate(ref_tokens):
                if m in ("rouge1", "rouge2"):
                    n = 1 if m == "rouge1" else 2
                    p, r, f = _ngram_score(cand_tokens, ref, n)
                elif m == "rougeL":
                    p, r, f = _rouge_l_score(cand_tokens, ref)
                else:  # rougeLsum
                    p, r, f = _rouge_lsum_score(cand_sents, ref_sents[idx])
                # Highest F1 wins; recall breaks ties, then the first reference.
                key = (f, r)
                if best_key is None or key > best_key:
                    best_key = key
                    best = (p, r, f)
            p, r, f = best
            per_metric[m]["p"].append(p)
            per_metric[m]["r"].append(r)
            per_metric[m]["f"].append(f)

    scores = {}
    for m in metrics:
        n = len(samples)
        scores[m] = {
            "precision": round(sum(per_metric[m]["p"]) / n, 6),
            "recall": round(sum(per_metric[m]["r"]) / n, 6),
            "f1": round(sum(per_metric[m]["f"]) / n, 6),
        }
    return {"op": "rouge", "scores": scores}


def run_operations(operations):
    out = []
    for item in operations:
        op = item["op"]
        if op == "bleu":
            out.append(compute_bleu(
                item["samples"],
                max_n=item.get("max_n", 4),
                smoothing=item.get("smoothing", "none"),
                epsilon=item.get("epsilon", 0.1),
                lowercase=item.get("lowercase", False),
            ))
        elif op == "rouge":
            out.append(compute_rouge(
                item["samples"],
                metrics=item["metrics"],
                lowercase=item.get("lowercase", False),
            ))
        else:
            raise ValueError(f"unsupported op: {op}")
    return out
