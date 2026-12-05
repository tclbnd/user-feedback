"""Basic OpenMetrics validator prototype."""
from .parser import MetricSchemaError, MetricParseError, split_samples


def parse_openmetrics(text):
    if not isinstance(text, str):
        raise MetricSchemaError("text must be a string")
    try:
        fams = split_samples(text)
        return {"ok": True, "error_code": None, "error": None, "families": fams}
    except MetricParseError as exc:
        return {"ok": False, "error_code": exc.code, "error": exc.message, "families": []}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) and case.get("name") else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise MetricSchemaError("case must be an object with operations list")
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict):
                raise MetricSchemaError("operation must be an object")
            if op.get("op") != "parse":
                raise MetricSchemaError(f"unsupported op: {op.get('op')!r}")
            res = parse_openmetrics(op.get("text"))
            results.append({"op": "parse", **res})
        return {"name": name, "valid": True, "error": None, "results": results}
    except MetricSchemaError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
