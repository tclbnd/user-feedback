"""Classification, agreement, and calibration metrics plus case dispatch."""
import math
from fractions import Fraction

from .text_metrics import (
    EvalStatError,
    _ensure_finite_number,
    _ensure_non_empty_str,
    _ensure_strict_int,
    evaluate_pass_at_k,
    evaluate_text_match,
)


def _label_set(value, field, distinct=True):
    """Validate a string-label list.

    The declared ``labels`` list must be distinct; per-sample ``y_true`` /
    ``y_pred`` lists are deduplicated instead of rejecting duplicates.
    """
    if not isinstance(value, list):
        raise EvalStatError(f"{field} must be a list of non-empty strings")
    deduped = set()
    for label in value:
        _ensure_non_empty_str(label, f"{field} label")
        if distinct and label in deduped:
            raise EvalStatError(f"duplicate label in {field}: {label}")
        deduped.add(label)
    return deduped


def evaluate_multilabel_f1(op):
    """Multi-label per-label statistics and Micro/Macro/Weighted F1."""
    if not isinstance(op, dict):
        raise EvalStatError("multilabel_f1 operation must be an object")

    declared = op.get("labels", None)
    if declared is not None:
        declared = _label_set(declared, "labels")

    samples = op.get("samples")
    if not isinstance(samples, list) or not samples:
        raise EvalStatError("multilabel_f1 samples must be a non-empty list")

    observed = set()
    parsed_samples = []
    for item in samples:
        if not isinstance(item, dict):
            raise EvalStatError("each multilabel_f1 sample must be an object")
        y_true_raw = item.get("y_true")
        y_pred_raw = item.get("y_pred")
        y_true = _label_set(y_true_raw, "y_true", distinct=False)
        y_pred = _label_set(y_pred_raw, "y_pred", distinct=False)
        if declared is not None:
            unknown = (y_true | y_pred) - declared
            if unknown:
                raise EvalStatError(
                    f"label(s) not in declared label set: {sorted(unknown)}"
                )
        observed |= y_true | y_pred
        parsed_samples.append((y_true, y_pred))

    label_list = sorted(declared if declared is not None else observed)

    per_label = {}
    total_tp = total_fp = total_fn = 0
    macro_sum = 0.0
    weighted_num = 0
    support_total = 0
    for label in label_list:
        tp = fp = fn = 0
        for y_true, y_pred in parsed_samples:
            in_true = label in y_true
            in_pred = label in y_pred
            if in_true and in_pred:
                tp += 1
            elif in_pred:
                fp += 1
            elif in_true:
                fn += 1
        support = tp + fn
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else 0.0

        total_tp += tp
        total_fp += fp
        total_fn += fn
        macro_sum += f1
        weighted_num += support * f1
        support_total += support

        per_label[label] = {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "support": support,
            "precision": round(precision, 6),
            "recall": round(recall, 6),
            "f1": round(f1, 6),
        }

    micro_p = total_tp / (total_tp + total_fp) if total_tp + total_fp else 0.0
    micro_r = total_tp / (total_tp + total_fn) if total_tp + total_fn else 0.0
    micro_f1 = (
        2 * total_tp / (2 * total_tp + total_fp + total_fn)
        if 2 * total_tp + total_fp + total_fn
        else 0.0
    )
    macro_f1 = macro_sum / len(label_list) if label_list else 0.0
    weighted_f1 = weighted_num / support_total if support_total else 0.0

    return {
        "op": "multilabel_f1",
        "sample_count": len(parsed_samples),
        "labels": label_list,
        "per_label": per_label,
        "micro_precision": round(micro_p, 6),
        "micro_recall": round(micro_r, 6),
        "micro_f1": round(micro_f1, 6),
        "macro_f1": round(macro_f1, 6),
        "weighted_f1": round(weighted_f1, 6),
    }


def evaluate_cohens_kappa(op):
    """Cohen's Kappa with a safe ``p_e == 1.0`` degenerate boundary."""
    if not isinstance(op, dict):
        raise EvalStatError("cohens_kappa operation must be an object")
    rater_a = op.get("rater_a")
    rater_b = op.get("rater_b")
    if not isinstance(rater_a, list) or not rater_a:
        raise EvalStatError("rater_a must be a non-empty list")
    if not isinstance(rater_b, list) or not rater_b:
        raise EvalStatError("rater_b must be a non-empty list")
    if len(rater_a) != len(rater_b):
        raise EvalStatError("rater_a and rater_b must have equal length")

    categories = set()
    count_a = {}
    count_b = {}
    agree = 0
    for a, b in zip(rater_a, rater_b):
        _ensure_non_empty_str(a, "rater_a label")
        _ensure_non_empty_str(b, "rater_b label")
        categories.add(a)
        categories.add(b)
        count_a[a] = count_a.get(a, 0) + 1
        count_b[b] = count_b.get(b, 0) + 1
        if a == b:
            agree += 1

    n_items = len(rater_a)
    sum_prod = sum(count_a.get(c, 0) * count_b.get(c, 0) for c in categories)
    observed = agree / n_items
    expected = sum_prod / (n_items * n_items)

    if sum_prod == n_items * n_items:
        # Degenerate p_e == 1.0: both raters emit one identical constant label.
        kappa = 1.0
    else:
        kappa = float(
            Fraction(n_items * agree - sum_prod, n_items * n_items - sum_prod)
        )

    return {
        "op": "cohens_kappa",
        "sample_count": n_items,
        "categories": sorted(categories),
        "observed_agreement": round(observed, 6),
        "expected_agreement": round(expected, 6),
        "kappa": round(kappa, 6),
    }


def evaluate_calibration(op):
    """Equal-width ECE / MCE with a closed first bin and left-open rest."""
    if not isinstance(op, dict):
        raise EvalStatError("calibration operation must be an object")
    num_bins = op.get("num_bins", 10)
    _ensure_strict_int(num_bins, "num_bins")
    if num_bins < 1:
        raise EvalStatError("num_bins must be >= 1")

    predictions = op.get("predictions")
    if not isinstance(predictions, list) or not predictions:
        raise EvalStatError("calibration predictions must be a non-empty list")

    bin_conf_sum = [0.0] * num_bins
    bin_correct_sum = [0] * num_bins
    bin_count = [0] * num_bins
    total = 0

    for item in predictions:
        if not isinstance(item, dict):
            raise EvalStatError("each calibration prediction must be an object")
        confidence = item.get("confidence")
        correct = item.get("correct")
        _ensure_finite_number(confidence, "confidence")
        if confidence < 0.0 or confidence > 1.0:
            raise EvalStatError("confidence must be within [0.0, 1.0]")
        if not isinstance(correct, bool):
            raise EvalStatError("correct must be a strict bool")

        # Bin 0 is closed [0, 1/M]; later bins are ((b-1)/M, b/M].
        index = math.ceil(confidence * num_bins) - 1
        if index < 0:
            index = 0
        elif index >= num_bins:
            index = num_bins - 1

        bin_conf_sum[index] += confidence
        bin_correct_sum[index] += 1 if correct else 0
        bin_count[index] += 1
        total += 1

    bins = []
    ece = 0.0
    mce = 0.0
    for index in range(num_bins):
        count = bin_count[index]
        if count == 0:
            bins.append({
                "bin": index + 1,
                "count": 0,
                "avg_confidence": None,
                "accuracy": None,
                "gap": None,
            })
            continue
        avg_confidence = bin_conf_sum[index] / count
        accuracy = bin_correct_sum[index] / count
        gap = abs(accuracy - avg_confidence)
        ece += (count / total) * gap
        if gap > mce:
            mce = gap
        bins.append({
            "bin": index + 1,
            "count": count,
            "avg_confidence": round(avg_confidence, 6),
            "accuracy": round(accuracy, 6),
            "gap": round(gap, 6),
        })

    return {
        "op": "calibration",
        "num_bins": num_bins,
        "sample_count": total,
        "ece": round(ece, 6),
        "mce": round(mce, 6),
        "bins": bins,
    }


def evaluate_case(case_data, default_name="case"):
    """Validate and evaluate a whole case, never raising for bad input."""
    if not isinstance(case_data, dict):
        return {
            "name": default_name,
            "valid": False,
            "error": "case must be an object",
            "results": [],
        }

    raw_name = case_data.get("name")
    if raw_name is None:
        name = default_name
    elif isinstance(raw_name, str) and raw_name:
        name = raw_name
    else:
        return {
            "name": default_name,
            "valid": False,
            "error": "case name must be a non-empty string when provided",
            "results": [],
        }

    try:
        operations = case_data.get("operations")
        if not isinstance(operations, list) or not operations:
            raise EvalStatError("operations must be a non-empty list")

        results = []
        for op in operations:
            if not isinstance(op, dict):
                raise EvalStatError("each operation must be an object")
            kind = op.get("op")
            if kind == "text_match":
                results.append(evaluate_text_match(op))
            elif kind == "pass_at_k":
                results.append(evaluate_pass_at_k(op))
            elif kind == "multilabel_f1":
                results.append(evaluate_multilabel_f1(op))
            elif kind == "cohens_kappa":
                results.append(evaluate_cohens_kappa(op))
            elif kind == "calibration":
                results.append(evaluate_calibration(op))
            else:
                raise EvalStatError(f"unknown op: {kind}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
