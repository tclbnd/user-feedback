"""Baseline BLEU/ROUGE implementation with known simplifications."""

from collections import Counter
import math


def _tok(s, lowercase):
    return (s.lower() if lowercase else s).split()


def _ngrams(tokens, n):
    return [tuple(tokens[i : i + n]) for i in range(len(tokens) - n + 1)]


def compute_bleu(samples, max_n=4, smoothing="none", epsilon=0.1, lowercase=False):
    matches = [0] * max_n
    totals = [0] * max_n
    cand_len = 0
    ref_len = 0
    for s in samples:
        c = _tok(s["candidate"], lowercase)
        refs = [_tok(r, lowercase) for r in s["references"]]
        cand_len += len(c)
        ref_len += len(refs[0])
        for n in range(1, max_n + 1):
            c_ng = Counter(_ngrams(c, n))
            r_ng = Counter()
            for r in refs:
                r_ng.update(_ngrams(r, n))
            matches[n - 1] += sum(min(cnt, r_ng[g]) for g, cnt in c_ng.items())
            totals[n - 1] += max(0, len(c) - n + 1)

    bp = 1.0 if cand_len > ref_len else (0.0 if cand_len == 0 else math.exp(1.0 - ref_len / cand_len))
    precs = [matches[i] / totals[i] if totals[i] > 0 else 0.0 for i in range(max_n)]
    if any(p <= 0 for p in precs):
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


def compute_rouge(samples, metrics, lowercase=False):
    scores = {}
    for m in metrics:
        ps, rs, fs = [], [], []
        for s in samples:
            c = _tok(s["candidate"], lowercase)
            r = _tok(s["references"][0], lowercase)
            n = 2 if m == "rouge2" else 1
            cc, rc = Counter(_ngrams(c, n)), Counter(_ngrams(r, n))
            ov = sum(min(cc[k], rc[k]) for k in cc)
            p = ov / sum(cc.values()) if cc else 0.0
            rec = ov / sum(rc.values()) if rc else 0.0
            f1 = (2 * p * rec / (p + rec)) if (p + rec) > 0 else 0.0
            ps.append(p)
            rs.append(rec)
            fs.append(f1)
        scores[m] = {
            "precision": round(sum(ps) / len(ps), 6),
            "recall": round(sum(rs) / len(rs), 6),
            "f1": round(sum(fs) / len(fs), 6),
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
