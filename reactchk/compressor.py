"""Trace compression (backtrack branch pruning) and case runner.

The compressor replays a *valid* trace on a live stack.  Every ``backtrack``
pops the failed exploration branch above its anchor thought and the marker
itself is discarded.  Surviving mainline steps are renumbered ``1..M`` while
their original ids are preserved as ``orig_step_id``.
"""
import copy
from typing import Any, Dict, List, Optional

from .validator import TraceSchemaError, find_anchor, validate_trace

_ACTION_TYPES = ("action", "actions")


def compress_trace(steps: List[Dict[str, Any]], config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Replay *steps*, prune backtrack branches and renumber the mainline."""
    val = validate_trace(steps, config)
    if not val["valid_trace"]:
        return {
            "valid_trace": False,
            "violations": val["violations"],
            "compressed_steps": None,
            "compression_stats": None,
        }

    live_stack: List[Dict[str, Any]] = []
    reverted_steps = 0
    backtrack_markers = 0

    for st in steps:
        stype = st["type"]
        if stype == "backtrack":
            backtrack_markers += 1
            anchor = find_anchor(st, live_stack)
            # Validation guarantees the anchor exists on the live stack here.
            anchor_pos = next(
                i for i, item in enumerate(live_stack)
                if item["step_id"] == anchor["step_id"]
            )
            reverted_steps += len(live_stack) - anchor_pos - 1
            del live_stack[anchor_pos + 1:]
        else:
            live_stack.append(st)

    compressed: List[Dict[str, Any]] = []
    for new_id, st in enumerate(live_stack, start=1):
        item = copy.deepcopy(st)
        item["orig_step_id"] = st["step_id"]
        item["step_id"] = new_id
        compressed.append(item)

    n = len(steps)
    effective = len(compressed)
    saved = n - effective
    return {
        "valid_trace": True,
        "violations": [],
        "compressed_steps": compressed,
        "compression_stats": {
            "original_steps": n,
            "effective_steps": effective,
            "reverted_steps": reverted_steps,
            "backtrack_markers": backtrack_markers,
            "saved_steps": saved,
            "compression_ratio": round(saved / n, 6) if n else 0.0,
        },
    }


def analyze_trace(steps: List[Dict[str, Any]], config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Combined validation, loop/error detection and backtrack compression."""
    val = validate_trace(steps, config)
    comp = compress_trace(steps, config)
    return {
        **val,
        "compressed_steps": comp["compressed_steps"],
        "compression_stats": comp["compression_stats"],
    }


def evaluate_case(case: Any, default_name: str = "case") -> Dict[str, Any]:
    """Evaluate a whole case object (one or more operations).

    Any :class:`TraceSchemaError` (bad case shape, config or step schema) turns
    the whole case into ``{"valid": false, ...}``; runtime lifecycle problems
    stay inside each operation's ``violations``.
    """
    name = (
        case.get("name")
        if isinstance(case, dict) and isinstance(case.get("name"), str)
        else default_name
    )
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list) or not case["operations"]:
            raise TraceSchemaError("case must be an object with a non-empty operations list")
        base_cfg = case.get("config") or {}
        if not isinstance(base_cfg, dict):
            raise TraceSchemaError("case config must be an object")
        results: List[Dict[str, Any]] = []
        for op in case["operations"]:
            if not isinstance(op, dict):
                raise TraceSchemaError("each operation must be an object")
            k = op.get("op")
            if not isinstance(op.get("steps"), list) or not op["steps"]:
                raise TraceSchemaError("operation %r requires a non-empty steps list" % (k,))
            op_cfg = op.get("config") or {}
            if not isinstance(op_cfg, dict):
                raise TraceSchemaError("operation config must be an object")
            merged = {**base_cfg, **op_cfg}
            if k == "validate":
                out = validate_trace(op["steps"], merged)
            elif k == "compress":
                out = compress_trace(op["steps"], merged)
            elif k == "analyze":
                out = analyze_trace(op["steps"], merged)
            else:
                raise TraceSchemaError("unsupported op: %r" % (k,))
            results.append({"op": k, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except TraceSchemaError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
