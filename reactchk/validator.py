"""Basic linear ReAct trace validator prototype."""
import json
from typing import Any, Dict, List, Optional, Tuple


class TraceSchemaError(ValueError):
    """Raised on malformed trace case configuration or step schemas."""


def canonical_call_signature(tool: str, args: Dict[str, Any]) -> Tuple[str, str]:
    return tool, json.dumps(args, ensure_ascii=False, separators=(",", ":"))


def validate_trace(steps: List[Dict[str, Any]], config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if not isinstance(steps, list) or not steps:
        raise TraceSchemaError("steps must be a non-empty list")
    cfg = config or {}
    max_rep = cfg.get("max_repeat", 3)
    req_final = cfg.get("require_final_answer", True)
    violations: List[Dict[str, Any]] = []
    alerts: List[Dict[str, Any]] = []
    pending: Optional[str] = None
    last_sig: Optional[Tuple[str, str]] = None
    run_len = 0
    tool_calls = 0
    has_final = False
    for st in steps:
        sid, stype = st.get("step_id"), st.get("type")
        if stype == "action":
            tool_calls += 1
            pending = st.get("call_id")
            sig = canonical_call_signature(st["tool"], st.get("args") or {})
            if sig == last_sig:
                run_len += 1
                if run_len == max_rep:
                    alerts.append({"kind": "repeat_loop", "step_id": sid, "tool": sig[0], "args_json": sig[1], "count": run_len})
            else:
                last_sig, run_len = sig, 1
        elif stype == "observation":
            if st.get("call_id") == pending:
                pending = None
        elif stype == "final_answer":
            has_final = True
    if pending is not None:
        violations.append({"step_id": None, "code": "unclosed_pending_calls", "message": f"unclosed call {pending}"})
    if req_final and not has_final:
        violations.append({"step_id": None, "code": "missing_final_answer", "message": "missing final_answer"})
    return {
        "valid_trace": len(violations) == 0,
        "violations": violations,
        "loop_alerts": alerts,
        "circuit_broken": len(alerts) > 0,
        "total_steps": len(steps),
        "tool_calls_count": tool_calls,
    }
