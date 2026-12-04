"""Baseline token-level NER metric calculator lacking span chunking and scheme validation."""
from collections import defaultdict


def _r6(v):
    x = round(float(v), 6)
    return 0.0 if x == 0.0 else x


def _prf(tp, fp, fn):
    p = tp / (tp + fp) if (tp + fp) else 0.0
    r = tp / (tp + fn) if (tp + fn) else 0.0
    f = (2 * p * r / (p + r)) if (p + r) else 0.0
    return p, r, f


def evaluate_ner(scheme, sequences, strict=False):
    counts = defaultdict(lambda: [0, 0, 0])
    for seq in sequences:
        for g, p in zip(seq["gold"], seq["pred"]):
            gt = g.split("-", 1)[1] if "-" in g else None
            pt = p.split("-", 1)[1] if "-" in p else None
            if gt == pt and gt is not None:
                counts[gt][0] += 1
            else:
                if pt is not None:
                    counts[pt][1] += 1
                if gt is not None:
                    counts[gt][2] += 1
    per = {}
    tot_tp = tot_fp = tot_fn = 0
    for t in sorted(counts):
        tp, fp, fn = counts[t]
        tot_tp += tp
        tot_fp += fp
        tot_fn += fn
        pr, rc, f1 = _prf(tp, fp, fn)
        per[t] = {"tp": tp, "fp": fp, "fn": fn, "support": tp + fn, "precision": _r6(pr), "recall": _r6(rc), "f1": _r6(f1)}
    mp, mr, mf = _prf(tot_tp, tot_fp, tot_fn)
    avg = {"precision": _r6(mp), "recall": _r6(mr), "f1": _r6(mf)}
    return {
        "op": "evaluate", "ok": True, "error_code": None, "scheme": scheme, "strict": strict,
        "micro": avg, "macro": avg, "weighted": avg, "per_type": per, "diagnostics": [],
    }


def run_scenario(operations):
    return [evaluate_ner(item["scheme"], item["sequences"], strict=item.get("strict", False)) for item in operations]
