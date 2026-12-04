"""Trace compression, combined analysis and case-level runner.

Compression replays a *valid* trace on a live stack: every ``backtrack`` pops
the failed exploratory branch (the steps above the anchor thought) and the
backtrack marker itself is dropped.  Surviving mainline steps are renumbered
``1..M`` while their original identifiers are preserved as ``orig_step_id``.
"""
import copy
from typing import Any, Dict, List, Optional

from .validator import TraceSchemaError, validate_trace

__all__ = ["compress_trace", "analyze_trace", "evaluate_case"]


def _replay_mainline(steps: List[Dict[str, Any]]):
    """Replay steps applying backtracks; return (mainline, reverted, markers)."""
    stack: List[Dict[str, Any]] = []
    reverted_steps = 0
    backtrack_markers = 0
    for st in steps:
        stype = st["type"]
        if stype == "backtrack":
            backtrack_markers += 1
            target_cp = st.get("target_checkpoint")
            target_id = st.get("target_step_id")
            anchor_idx = None
            if target_cp is not None:
                for idx in range(len(stack) - 1, -1, -1):
                    node = stack[idx]
                    if node.get("type") == "thought" and node.get("checkpoint_id") == target_cp:
                        anchor_idx = idx
                        break
            else:
                for idx, node in enumerate(stack):
                    if node.get("step_id") == target_id and node.get("type") == "thought":
                        anchor_idx = idx
                        break
            # Validation already guarantees the anchor exists on the live stack.
            assert anchor_idx is not None, "backtrack anchor missing despite valid trace"
            reverted_steps += len(stack) - (anchor_idx + 1)
            del stack[anchor_idx + 1:]
        else:
            stack.append(st)
    return stack, reverted_steps, backtrack_markers


def compress_trace(steps: List[Dict[str, Any]], config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    val = validate_trace(steps, config)
    if not val["valid_trace"]:
        return {
            "valid_trace": False,
            "violations": val["violations"],
            "compressed_steps": None,
            "compression_stats": None,
        }

    mainline, reverted_steps, backtrack_markers = _replay_mainline(steps)
    compressed: List[Dict[str, Any]] = []
    for new_id, st in enumerate(mainline, start=1):
        item = copy.deepcopy(st)
        item["orig_step_id"] = st["step_id"]
        item["step_id"] = new_id
        compressed.append(item)

    original_steps = len(steps)
    effective_steps = len(compressed)
    saved_steps = original_steps - effective_steps
    ratio = round(saved_steps / original_steps, 6) if original_steps else 0.0
    return {
        "valid_trace": True,
        "violations": [],
        "compressed_steps": compressed,
        "compression_stats": {
            "original_steps": original_steps,
            "effective_steps": effective_steps,
            "reverted_steps": reverted_steps,
            "backtrack_markers": backtrack_markers,
            "saved_steps": saved_steps,
            "compression_ratio": ratio,
        },
    }


def analyze_trace(steps: List[Dict[str, Any]], config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Validate once, then attach compression output to the validation report."""
    val = validate_trace(steps, config)
    if not val["valid_trace"]:
        return {**val, "compressed_steps": None, "compression_stats": None}
    mainline, reverted_steps, backtrack_markers = _replay_mainline(steps)
    compressed: List[Dict[str, Any]] = []
    for new_id, st in enumerate(mainline, start=1):
        item = copy.deepcopy(st)
        item["orig_step_id"] = st["step_id"]
        item["step_id"] = new_id
        compressed.append(item)

    original_steps = len(steps)
    effective_steps = len(compressed)
    saved_steps = original_steps - effective_steps
    ratio = round(saved_steps / original_steps, 6) if original_steps else 0.0
    return {
        **val,
        "compressed_steps": compressed,
        "compression_stats": {
            "original_steps": original_steps,
            "effective_steps": effective_steps,
            "reverted_steps": reverted_steps,
            "backtrack_markers": backtrack_markers,
            "saved_steps": saved_steps,
            "compression_ratio": ratio,
        },
    }


def evaluate_case(case: Any, default_name: str = "case") -> Dict[str, Any]:
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list) or not case["operations"]:
            raise TraceSchemaError("case must be an object with a non-empty operations list")
        base_cfg = case.get("config") or {}
        if not isinstance(base_cfg, dict):
            raise TraceSchemaError("case config must be an object")
        results: List[Dict[str, Any]] = []
        for op in case["operations"]:
            if not isinstance(op, dict) or not isinstance(op.get("op"), str):
                raise TraceSchemaError("each operation must be an object with a string 'op'")
            kind = op["op"]
            op_cfg = op.get("config") or {}
            if not isinstance(op_cfg, dict):
                raise TraceSchemaError("operation config must be an object")
            merged = {**base_cfg, **op_cfg}
            if "steps" not in op:
                raise TraceSchemaError("operation '" + kind + "' requires a steps list")
            if kind == "validate":
                out = validate_trace(op["steps"], merged)
            elif kind == "compress":
                out = compress_trace(op["steps"], merged)
            elif kind == "analyze":
                out = analyze_trace(op["steps"], merged)
            else:
                raise TraceSchemaError("unsupported op: " + repr(kind))
            results.append({"op": kind, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except TraceSchemaError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
