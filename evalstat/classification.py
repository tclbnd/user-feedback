"""Classification, agreement, and calibration metrics dispatcher."""
from .text_metrics import EvalStatError, evaluate_pass_at_k, evaluate_text_match


def evaluate_multilabel_f1(op):
    raise EvalStatError("multilabel_f1 is not implemented")


def evaluate_cohens_kappa(op):
    raise EvalStatError("cohens_kappa is not implemented")


def evaluate_calibration(op):
    raise EvalStatError("calibration is not implemented")


def evaluate_case(case_data, default_name="case"):
    name = case_data.get("name") or default_name if isinstance(case_data, dict) else default_name
    try:
        if not isinstance(case_data, dict):
            raise EvalStatError("case must be an object")
        results = []
        for op in case_data.get("operations", []):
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
