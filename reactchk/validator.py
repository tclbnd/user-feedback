"""Full ReAct / Tool-Use execution-trace state-machine validator.

Capabilities
------------
* strict step / config schema validation (raises :class:`TraceSchemaError`);
* a ReAct / Tool-Use lifecycle state machine with parallel ``actions``,
  pending ``call_id`` tracking and backtrack-aware live stacks;
* key-order-insensitive canonical call signatures;
* consecutive-repeat, period-2 / period-3 oscillation and consecutive-error
  circuit-breaker detection.
"""
import json
import math
from typing import Any, Dict, List, Optional, Set, Tuple

__all__ = ["TraceSchemaError", "canonical_call_signature", "validate_trace"]

_STEP_TYPES = ("thought", "action", "actions", "observation", "backtrack", "final_answer")


class TraceSchemaError(ValueError):
    """Raised on malformed trace case configuration or step schemas."""


# --------------------------------------------------------------------------- #
# Primitive helpers
# --------------------------------------------------------------------------- #
def _is_int(value: Any) -> bool:
    """True for genuine ints only (``bool`` is explicitly rejected)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and len(value) > 0


def _ensure_finite(value: Any, path: str) -> None:
    """Recursively assert that ``value`` only contains finite JSON data."""
    if isinstance(value, bool) or isinstance(value, str) or value is None or isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TraceSchemaError("non-finite float at " + path)
        return
    if isinstance(value, list):
        for i, item in enumerate(value):
            _ensure_finite(item, path + "[" + str(i) + "]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise TraceSchemaError("non-string object key at " + path)
            _ensure_finite(item, path + "." + key)
        return
    raise TraceSchemaError("unsupported JSON value type at " + path + ": " + type(value).__name__)


def _normalize(value: Any) -> Any:
    """Return a JSON-native copy with integral floats collapsed to ints.

    Booleans stay distinct from ints so ``true`` never compares equal to ``1``.
    Dict key order is normalized later by ``json.dumps(sort_keys=True)``.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int) or isinstance(value, str) or value is None:
        return value
    if isinstance(value, float):
        if value.is_integer():
            return int(value)  # 1.0 -> 1, -0.0 -> 0
        return value
    if isinstance(value, list):
        return [_normalize(v) for v in value]
    if isinstance(value, dict):
        return {k: _normalize(v) for k, v in value.items()}
    raise TraceSchemaError("cannot canonicalize value of type " + type(value).__name__)


def canonical_call_signature(tool: str, args: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    """Return ``(tool, canonical_args_json)`` ignoring JSON key ordering.

    Integral floats are normalized to integers (``1.0 -> 1``, ``-0.0 -> 0``)
    while booleans remain distinct from integers (``true != 1``).
    """
    normalized = _normalize(args or {})
    payload = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return tool, payload


# --------------------------------------------------------------------------- #
# Config / step schema validation
# --------------------------------------------------------------------------- #
def _validate_config(config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    cfg = config or {}
    if not isinstance(cfg, dict):
        raise TraceSchemaError("config must be an object")

    def int_option(name: str, default: int, minimum: int) -> int:
        if name not in cfg:
            return default
        raw = cfg[name]
        if not _is_int(raw) or raw < minimum:
            raise TraceSchemaError("config." + name + " must be an int >= " + str(minimum))
        return raw

    def bool_option(name: str, default: bool) -> bool:
        if name not in cfg:
            return default
        raw = cfg[name]
        if not isinstance(raw, bool):
            raise TraceSchemaError("config." + name + " must be a bool")
        return raw

    return {
        "max_repeat": int_option("max_repeat", 3, 2),
        "max_oscillation_cycles": int_option("max_oscillation_cycles", 2, 2),
        "max_consecutive_errors": int_option("max_consecutive_errors", 3, 1),
        "require_final_answer": bool_option("require_final_answer", True),
    }


def _validate_call_object(call: Any, path: str) -> Dict[str, Any]:
    if not isinstance(call, dict):
        raise TraceSchemaError(path + " must be an object")
    cid = call.get("call_id")
    tool = call.get("tool")
    if not _is_nonempty_str(cid):
        raise TraceSchemaError(path + ".call_id must be a non-empty string")
    if not _is_nonempty_str(tool):
        raise TraceSchemaError(path + ".tool must be a non-empty string")
    args = call.get("args")
    if not isinstance(args, dict):
        raise TraceSchemaError(path + ".args must be an object")
    _ensure_finite(args, path + ".args")
    return {"call_id": cid, "tool": tool, "args": args}


def _validate_steps(steps: Any) -> List[Dict[str, Any]]:
    if not isinstance(steps, list) or not steps:
        raise TraceSchemaError("steps must be a non-empty list")
    seen_ids: Set[int] = set()
    checkpoints: Set[str] = set()
    prev_id = 0
    validated: List[Dict[str, Any]] = []
    for i, st in enumerate(steps):
        path = "steps[" + str(i) + "]"
        if not isinstance(st, dict):
            raise TraceSchemaError(path + " must be an object")
        sid = st.get("step_id")
        if not _is_int(sid) or sid <= 0:
            raise TraceSchemaError(path + ".step_id must be a positive integer")
        if sid <= prev_id:
            raise TraceSchemaError(path + ".step_id must be strictly increasing")
        prev_id = sid
        if sid in seen_ids:
            raise TraceSchemaError("duplicate step_id " + str(sid))
        seen_ids.add(sid)

        stype = st.get("type")
        if stype not in _STEP_TYPES:
            raise TraceSchemaError(path + ".type must be one of " + str(list(_STEP_TYPES)))

        if stype == "thought":
            if not isinstance(st.get("content"), str):
                raise TraceSchemaError(path + ".content must be a string")
            cp = st.get("checkpoint_id")
            if cp is not None:
                if not _is_nonempty_str(cp):
                    raise TraceSchemaError(path + ".checkpoint_id must be a non-empty string")
                if cp in checkpoints:
                    raise TraceSchemaError("duplicate checkpoint_id " + repr(cp))
                checkpoints.add(cp)
        elif stype == "action":
            _validate_call_object(st, path)
        elif stype == "actions":
            calls = st.get("calls")
            if not isinstance(calls, list) or not calls:
                raise TraceSchemaError(path + ".calls must be a non-empty list")
            for j, call in enumerate(calls):
                _validate_call_object(call, path + ".calls[" + str(j) + "]")
        elif stype == "observation":
            if not _is_nonempty_str(st.get("call_id")):
                raise TraceSchemaError(path + ".call_id must be a non-empty string")
            if st.get("status") not in ("ok", "error"):
                raise TraceSchemaError(path + ".status must be 'ok' or 'error'")
            _ensure_finite(st.get("output"), path + ".output")
        elif stype == "backtrack":
            if not isinstance(st.get("reason"), str):
                raise TraceSchemaError(path + ".reason must be a string")
            has_target_id = "target_step_id" in st
            has_target_cp = "target_checkpoint" in st
            if has_target_id == has_target_cp:
                raise TraceSchemaError(
                    path + " requires exactly one of target_step_id / target_checkpoint"
                )
            if has_target_id:
                tid = st["target_step_id"]
                if not _is_int(tid) or tid <= 0:
                    raise TraceSchemaError(path + ".target_step_id must be a positive integer")
            else:
                if not _is_nonempty_str(st["target_checkpoint"]):
                    raise TraceSchemaError(path + ".target_checkpoint must be a non-empty string")
        elif stype == "final_answer":
            if not isinstance(st.get("content"), str):
                raise TraceSchemaError(path + ".content must be a string")
        validated.append(st)
    return validated


# --------------------------------------------------------------------------- #
# Loop / oscillation detection helpers
# --------------------------------------------------------------------------- #
def _rotation_key(window: List[Tuple[str, str]]) -> Tuple[Tuple[str, str], ...]:
    """Canonical, rotation-invariant key of a periodic signature window."""
    n = len(window)
    rotations = [tuple(window[i:] + window[:i]) for i in range(n)]
    return min(rotations)


def _detect_oscillation(
    history: List[Tuple[str, str]],
    sid: int,
    cfg: Dict[str, Any],
    alerts: List[Dict[str, Any]],
    episodes: Dict[Tuple[int, Tuple[Tuple[str, str], ...]], int],
) -> None:
    """Detect trailing period-2 then period-3 alternating call patterns.

    ``episodes`` maps ``(period, rotation-invariant signature key)`` to the
    history length at which the episode last matched.  An episode is treated as
    continuous only when it matched at the previous history length; once an
    intervening call breaks the pattern, a later restart emits a fresh alert.
    """
    history_len = len(history)
    for period in (2, 3):
        cycles = cfg["max_oscillation_cycles"]
        span = period * cycles
        if history_len < span:
            continue
        window = history[-span:]
        base = window[:period]
        if len(set(base)) < 2:  # uniform A, A, ... never counts as oscillation
            continue
        if any(window[k] != base[k % period] for k in range(span)):
            continue
        key = (period, _rotation_key(base))
        if episodes.get(key) == history_len - 1:
            episodes[key] = history_len  # same continuous episode, no new alert
            continue
        tools = [sig[0] for sig in base]
        alerts.append(
            {"kind": "oscillation_loop", "step_id": sid, "period": period,
             "cycles": cycles, "tools": tools}
        )
        episodes[key] = history_len


# --------------------------------------------------------------------------- #
# Main state machine
# --------------------------------------------------------------------------- #
def _violation(step_id: Optional[int], code: str, message: str) -> Dict[str, Any]:
    return {"step_id": step_id, "code": code, "message": message}


def _find_anchor(stack: List[Dict[str, Any]], step: Dict[str, Any]):
    """Locate the live thought anchor for a backtrack step.

    Returns the stack index of the anchor, ``-1`` when the target step exists
    on the live stack but is not a thought, and ``None`` when it is absent.
    """
    if "target_checkpoint" in step:
        target_cp = step["target_checkpoint"]
        for idx in range(len(stack) - 1, -1, -1):
            node = stack[idx]
            if node.get("type") == "thought" and node.get("checkpoint_id") == target_cp:
                return idx
        return None
    target_id = step["target_step_id"]
    for idx, node in enumerate(stack):
        if node.get("step_id") == target_id:
            return idx if node.get("type") == "thought" else -1
    return None


def validate_trace(steps: List[Dict[str, Any]], config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = _validate_config(config)
    steps = _validate_steps(steps)

    violations: List[Dict[str, Any]] = []
    alerts: List[Dict[str, Any]] = []

    stack: List[Dict[str, Any]] = []            # live steps (backtrack-aware)
    pending: Set[str] = set()                    # call_ids awaiting observation
    resolved: Set[str] = set()                   # call_ids already observed
    seen_call_ids: Set[str] = set()              # every call_id ever issued
    tip = "start"                                # start|thought|action|observation|final
    backtracked = False                          # last transition was a valid backtrack
    has_final = False
    ever_thought = False

    call_history: List[Tuple[str, str]] = []
    last_sig: Optional[Tuple[str, str]] = None
    repeat_run = 0
    repeat_fired = False
    oscillation_episodes: Dict[Tuple[int, Tuple[Tuple[str, str], ...]], int] = {}
    error_streak = 0
    tool_calls = 0

    for st in steps:
        sid = st["step_id"]
        stype = st["type"]

        if has_final:
            violations.append(
                _violation(sid, "step_after_final_answer",
                           "step " + str(sid) + " appended after final_answer")
            )
            continue

        if stype == "thought":
            if pending:
                violations.append(
                    _violation(sid, "unresolved_pending_calls",
                               "thought issued while calls pending: " + str(sorted(pending)))
                )
            if tip == "thought" and not backtracked:
                violations.append(
                    _violation(sid, "consecutive_thought",
                               "consecutive thought without an intervening action")
                )
            stack.append(st)
            tip = "thought"
            backtracked = False
            ever_thought = True

        elif stype in ("action", "actions"):
            calls = [st] if stype == "action" else st["calls"]
            if pending:
                violations.append(
                    _violation(sid, "action_while_pending",
                               "action issued while calls pending: " + str(sorted(pending)))
                )
            if tip != "thought":
                violations.append(
                    _violation(sid, "action_without_thought",
                               "action issued without a preceding thought")
                )
            for call in calls:
                cid = call["call_id"]
                if cid in seen_call_ids:
                    violations.append(
                        _violation(sid, "duplicate_call_id", "call_id " + repr(cid) + " reused")
                    )
                seen_call_ids.add(cid)
                pending.add(cid)
                sig = canonical_call_signature(call["tool"], call.get("args"))
                call_history.append(sig)
                tool_calls += 1

                # Consecutive identical-signature repeat detection.
                if sig == last_sig:
                    repeat_run += 1
                    if repeat_run == cfg["max_repeat"] and not repeat_fired:
                        alerts.append(
                            {"kind": "repeat_loop", "step_id": sid, "tool": sig[0],
                             "args_json": sig[1], "count": repeat_run}
                        )
                        repeat_fired = True
                else:
                    last_sig = sig
                    repeat_run = 1
                    repeat_fired = False
                _detect_oscillation(call_history, sid, cfg, alerts, oscillation_episodes)
            tip = "action"
            backtracked = False

        elif stype == "observation":
            cid = st["call_id"]
            if cid in resolved:
                violations.append(
                    _violation(sid, "duplicate_observation",
                               "duplicate observation for call " + repr(cid))
                )
            elif cid not in pending:
                violations.append(
                    _violation(sid, "orphan_observation",
                               "observation for call not currently pending: " + repr(cid))
                )
            else:
                pending.discard(cid)
                resolved.add(cid)
            if st["status"] == "error":
                error_streak += 1
                if error_streak == cfg["max_consecutive_errors"]:
                    alerts.append(
                        {"kind": "consecutive_errors", "step_id": sid,
                         "count": error_streak, "call_id": cid}
                    )
            else:
                error_streak = 0
            tip = "observation"

        elif stype == "backtrack":
            if pending:
                violations.append(
                    _violation(sid, "backtrack_while_pending",
                               "backtrack issued while calls pending: " + str(sorted(pending)))
                )
            anchor_idx = _find_anchor(stack, st)
            if anchor_idx is None or anchor_idx == -1:
                violations.append(
                    _violation(sid, "invalid_backtrack_target",
                               "backtrack target does not exist on the live thought stack")
                )
                backtracked = False
            else:
                del stack[anchor_idx + 1:]
                tip = "thought"
                backtracked = True

        elif stype == "final_answer":
            if pending:
                violations.append(
                    _violation(sid, "unresolved_pending_calls",
                               "final_answer issued while calls pending: " + str(sorted(pending)))
                )
            if not ever_thought:
                violations.append(
                    _violation(sid, "final_answer_without_thought",
                               "final_answer issued without any prior thought")
                )
            stack.append(st)
            tip = "final"
            has_final = True

    if pending:
        violations.append(
            _violation(None, "unclosed_pending_calls",
                       "trace ends with pending calls: " + str(sorted(pending)))
        )
    if cfg["require_final_answer"] and not has_final:
        violations.append(
            _violation(None, "missing_final_answer", "trace does not reach final_answer")
        )

    return {
        "valid_trace": len(violations) == 0,
        "violations": violations,
        "loop_alerts": alerts,
        "circuit_broken": len(alerts) > 0,
        "total_steps": len(steps),
        "tool_calls_count": tool_calls,
    }
