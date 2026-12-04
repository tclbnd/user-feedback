"""Basic trace compression and case runner prototype."""
import copy
from typing import Any, Dict, List, Optional
from .validator import TraceSchemaError, validate_trace


def compress_trace(steps: List[Dict[str, Any]], config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    val = validate_trace(steps, config)
    if not val["valid_trace"]:
        return {"valid_trace": False, "violations": val["violations"], "compressed_steps": None, "compression_stats": None}
    out = []
    for idx, st in enumerate(steps, start=1):
        item = copy.deepcopy(st)
        item["orig_step_id"] = st["step_id"]
        item["step_id"] = idx
        out.append(item)
    n = len(steps)
    return {
        "valid_trace": True,
        "violations": [],
        "compressed_steps": out,
        "compression_stats": {
            "original_steps": n, "effective_steps": len(out),
            "reverted_steps": 0, "backtrack_markers": 0,
            "saved_steps": 0, "compression_ratio": 0.0,
        },
    }


def analyze_trace(steps: List[Dict[str, Any]], config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    val = validate_trace(steps, config)
    comp = compress_trace(steps, config)
    return {**val, "compressed_steps": comp["compressed_steps"], "compression_stats": comp["compression_stats"]}


def evaluate_case(case: Any, default_name: str = "case") -> Dict[str, Any]:
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list) or not case["operations"]:
            raise TraceSchemaError("case must be an object with a non-empty operations list")
        base_cfg = case.get("config") or {}
        results: List[Dict[str, Any]] = []
        for op in case["operations"]:
            k = op.get("op")
            merged = {**base_cfg, **(op.get("config") or {})}
            if k == "validate":
                out = validate_trace(op["steps"], merged)
            elif k == "compress":
                out = compress_trace(op["steps"], merged)
            elif k == "analyze":
                out = analyze_trace(op["steps"], merged)
            else:
                raise TraceSchemaError(f"unsupported op: {k!r}")
            results.append({"op": k, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except TraceSchemaError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
