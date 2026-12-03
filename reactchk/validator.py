"""ReAct / Tool-Use execution trace state-machine validator.

Implements:
  * strict per-step schema validation (raises :class:`TraceSchemaError`);
  * a full ReAct / Tool-Use lifecycle state machine covering parallel
    ``actions`` with ``call_id`` convergence, re-send / orphan / duplicate
    observation interception and ``final_answer`` guards;
  * key-order-insensitive canonical call signatures powering consecutive
    repeat and period-2/3 oscillation detection plus a consecutive-error
    circuit breaker.
"""
import json
import math
from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "TraceSchemaError",
    "canonical_call_signature",
    "validate_trace",
    "find_anchor",
]

# Allowed step types.
_STEP_TYPES = {"thought", "action", "actions", "observation", "backtrack", "final_answer"}
# Types that count as tool-invoking steps in the lifecycle.
_ACTION_TYPES = ("action", "actions")
# Default circuit-breaker thresholds.
_DEFAULTS = {
    "max_repeat": 3,
    "max_oscillation_cycles": 2,
    "max_consecutive_errors": 3,
    "require_final_answer": True,
}
# Integer config knobs: (key, minimum value).
_INT_KNOBS = (
    ("max_repeat", 2),
    ("max_oscillation_cycles", 2),
    ("max_consecutive_errors", 1),
)


class TraceSchemaError(ValueError):
    """Raised on malformed trace case configuration or step schemas.

    Runtime lifecycle problems are *not* raised: they are collected as
    violation records by :func:`validate_trace`.
    """


# --------------------------------------------------------------------------- #
# Canonical signatures
# --------------------------------------------------------------------------- #
def _is_real_int(value: Any) -> bool:
    """True for genuine ints (``bool`` is deliberately excluded)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _canonicalize(value: Any) -> Any:
    """Normalize a JSON value so equal semantic values share one encoding.

    * dict keys are recursively sorted (handled by ``json.dumps(sort_keys=True)``);
    * floats that are whole numbers (``1.0``, ``-0.0``) collapse to ints so
      ``0.0 == 0`` and ``-0.0 == 0``;
    * ``bool`` stays distinct from ``int`` (``true != 1``);
    * nested lists/dicts are normalized recursively.
    """
    if isinstance(value, bool):
        return value
    if _is_real_int(value):
        return value
    if isinstance(value, float):
        if math.isfinite(value) and float(value).is_integer():
            return int(value)
        return value
    if isinstance(value, dict):
        return {k: _canonicalize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_canonicalize(v) for v in value]
    return value


def canonical_call_signature(tool: str, args: Dict[str, Any]) -> Tuple[str, str]:
    """Return ``(tool, canonical_args_json)`` ignoring JSON key ordering.

    The JSON fragment is compact, UTF-8 friendly and produced from a
    recursively normalized copy of *args*.
    """
    normalized = _canonicalize(args if isinstance(args, dict) else {})
    payload = json.dumps(
        normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return tool, payload


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
def _parse_config(config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    cfg = dict(_DEFAULTS)
    if config is None:
        return cfg
    if not isinstance(config, dict):
        raise TraceSchemaError("config must be an object")
    for key, minimum in _INT_KNOBS:
        if key in config:
            value = config[key]
            if not _is_real_int(value) or value < minimum:
                raise TraceSchemaError(
                    "config.%s must be an int >= %d (bool is not allowed)" % (key, minimum)
                )
            cfg[key] = value
    if "require_final_answer" in config:
        if not isinstance(config["require_final_answer"], bool):
            raise TraceSchemaError("config.require_final_answer must be a bool")
        cfg["require_final_answer"] = config["require_final_answer"]
    return cfg


# --------------------------------------------------------------------------- #
# Finite JSON value / schema helpers
# --------------------------------------------------------------------------- #
def _is_finite_json(value: Any) -> bool:
    """Validate that *value* contains only finite JSON-compatible data."""
    if isinstance(value, bool):
        return True
    if _is_real_int(value) or isinstance(value, str) or value is None:
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _is_finite_json(v) for k, v in value.items())
    if isinstance(value, list):
        return all(_is_finite_json(v) for v in value)
    return False


def _require_non_empty_str(obj: Dict[str, Any], key: str, sid: Any) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value:
        raise TraceSchemaError("step %r: '%s' must be a non-empty string" % (sid, key))
    return value


def _validate_call_obj(call: Any, sid: Any, index: Optional[int] = None) -> Dict[str, Any]:
    where = "step %r calls[%r]" % (sid, index) if index is not None else "step %r" % (sid,)
    if not isinstance(call, dict):
        raise TraceSchemaError("%s: call must be an object" % where)
    _require_non_empty_str(call, "call_id", sid)
    _require_non_empty_str(call, "tool", sid)
    args = call.get("args")
    if not isinstance(args, dict):
        raise TraceSchemaError("%s: 'args' must be an object" % where)
    if not _is_finite_json(args):
        raise TraceSchemaError("%s: 'args' contains non-finite or non-JSON values" % where)
    return call


def _validate_steps_schema(steps: Any) -> None:
    if not isinstance(steps, list) or not steps:
        raise TraceSchemaError("steps must be a non-empty list")
    seen_ids = set()
    checkpoints = set()
    prev_id = 0
    for st in steps:
        if not isinstance(st, dict):
            raise TraceSchemaError("each step must be an object")
        sid = st.get("step_id")
        if not _is_real_int(sid) or sid <= 0:
            raise TraceSchemaError("step_id must be a positive integer: %r" % (sid,))
        if sid <= prev_id:
            raise TraceSchemaError(
                "step_id must be strictly increasing (got %r after %r)" % (sid, prev_id)
            )
        if sid in seen_ids:  # pragma: no cover - strictly increasing already excludes this
            raise TraceSchemaError("duplicate step_id %r" % (sid,))
        seen_ids.add(sid)
        prev_id = sid

        stype = st.get("type")
        if stype not in _STEP_TYPES:
            raise TraceSchemaError("step %r: unsupported type %r" % (sid, stype))

        if stype == "thought":
            if not isinstance(st.get("content"), str):
                raise TraceSchemaError("step %r: thought requires string 'content'" % (sid,))
            if "checkpoint_id" in st:
                cp = st["checkpoint_id"]
                if not isinstance(cp, str) or not cp:
                    raise TraceSchemaError(
                        "step %r: checkpoint_id must be a non-empty string" % (sid,)
                    )
                if cp in checkpoints:
                    raise TraceSchemaError("step %r: duplicate checkpoint_id %r" % (sid, cp))
                checkpoints.add(cp)

        elif stype == "action":
            _validate_call_obj(st, sid)

        elif stype == "actions":
            calls = st.get("calls")
            if not isinstance(calls, list) or not calls:
                raise TraceSchemaError("step %r: 'calls' must be a non-empty list" % (sid,))
            for idx, call in enumerate(calls):
                _validate_call_obj(call, sid, idx)

        elif stype == "observation":
            _require_non_empty_str(st, "call_id", sid)
            if st.get("status") not in ("ok", "error"):
                raise TraceSchemaError(
                    "step %r: observation status must be 'ok' or 'error'" % (sid,)
                )
            if not _is_finite_json(st.get("output")):
                raise TraceSchemaError("step %r: 'output' must be a finite JSON value" % (sid,))

        elif stype == "backtrack":
            if not isinstance(st.get("reason"), str):
                raise TraceSchemaError("step %r: backtrack requires string 'reason'" % (sid,))
            has_target_id = "target_step_id" in st
            has_target_cp = "target_checkpoint" in st
            if has_target_id == has_target_cp:
                raise TraceSchemaError(
                    "step %r: backtrack requires exactly one of "
                    "target_step_id or target_checkpoint" % (sid,)
                )
            if has_target_id:
                target = st["target_step_id"]
                if not _is_real_int(target) or target < 1:
                    raise TraceSchemaError(
                        "step %r: target_step_id must be an int >= 1" % (sid,)
                    )
            else:
                target = st["target_checkpoint"]
                if not isinstance(target, str) or not target:
                    raise TraceSchemaError(
                        "step %r: target_checkpoint must be a non-empty string" % (sid,)
                    )

        elif stype == "final_answer":
            if not isinstance(st.get("content"), str):
                raise TraceSchemaError(
                    "step %r: final_answer requires string 'content'" % (sid,)
                )


# --------------------------------------------------------------------------- #
# Oscillation detection
# --------------------------------------------------------------------------- #
def _rotation_key(signatures: Tuple[Tuple[str, str], ...]) -> Tuple[Tuple[str, str], ...]:
    """Canonical de-duplication key for a cyclic pattern (minimum rotation)."""
    n = len(signatures)
    return min(tuple(signatures[(i + j) % n] for j in range(n)) for i in range(n))


# --------------------------------------------------------------------------- #
# State machine
# --------------------------------------------------------------------------- #
class _TraceMachine:
    def __init__(self, cfg: Dict[str, Any]):
        self.cfg = cfg
        self.violations: List[Dict[str, Any]] = []
        self.alerts: List[Dict[str, Any]] = []
        # Lifecycle state.
        self.pending: Dict[str, Dict[str, Any]] = {}
        self.resolved: Dict[str, Any] = {}
        self.seen_call_ids: set = set()
        # Marker of the previous live step type; drives thought/action adjacency.
        self.prev_marker: Optional[str] = None
        self.ever_thought = False
        self.final_done = False
        # Loop / oscillation history (survives backtracks).
        self.history: List[Tuple[str, str]] = []
        self.active_osc_key: Optional[Tuple[Any, ...]] = None
        self.error_streak = 0
        self.tool_calls = 0

    # -- helpers ------------------------------------------------------------ #
    def _violate(self, sid: Optional[int], code: str, message: str) -> None:
        self.violations.append({"step_id": sid, "code": code, "message": message})

    def _record_calls(self, sid: int, calls: List[Dict[str, Any]]) -> None:
        """Register tool calls: duplicate ids, repeat/oscillation detection."""
        for call in calls:
            cid = call["call_id"]
            tool = call["tool"]
            sig = canonical_call_signature(tool, call.get("args") or {})
            if cid in self.seen_call_ids:
                self._violate(
                    sid,
                    "duplicate_call_id",
                    "call_id %r is reused (each call_id must be unique in the trace)" % (cid,),
                )
            else:
                self.seen_call_ids.add(cid)
            self.tool_calls += 1
            self.history.append(sig)
            self._check_repeat(sid, sig)
            self._check_oscillation(sid)

    def _check_repeat(self, sid: int, sig: Tuple[str, str]) -> None:
        max_repeat = self.cfg["max_repeat"]
        run = 0
        for item in reversed(self.history):
            if item != sig:
                break
            run += 1
        # Emit exactly once: at the moment the trailing run reaches threshold.
        if run == max_repeat:
            self.alerts.append({
                "kind": "repeat_loop",
                "step_id": sid,
                "tool": sig[0],
                "args_json": sig[1],
                "count": run,
            })

    def _check_oscillation(self, sid: int) -> None:
        max_cycles = self.cfg["max_oscillation_cycles"]
        for period in (2, 3):
            width = period * max_cycles
            if len(self.history) < width:
                continue
            window = self.history[-width:]
            base = tuple(window[:period])
            if len(set(base)) < 2:
                # Uniform window (A, A, A, ...) is a repeat, not an oscillation.
                continue
            if all(window[i] == base[i % period] for i in range(width)):
                key = (period,) + _rotation_key(base)
                if key != self.active_osc_key:
                    self.active_osc_key = key
                    self.alerts.append({
                        "kind": "oscillation_loop",
                        "step_id": sid,
                        "period": period,
                        "cycles": max_cycles,
                        "tools": [s[0] for s in base],
                    })
                return
        self.active_osc_key = None

    # -- step handlers ------------------------------------------------------ #
    def handle_thought(self, st: Dict[str, Any]) -> None:
        sid = st["step_id"]
        if self.pending:
            self._violate(
                sid,
                "unresolved_pending_calls",
                "thought issued while calls pending: %r" % (sorted(self.pending),),
            )
        if self.prev_marker == "thought":
            self._violate(
                sid,
                "consecutive_thought",
                "two thought steps in a row without an intervening action or backtrack",
            )
        self.prev_marker = "thought"
        self.ever_thought = True

    def handle_action_step(self, st: Dict[str, Any]) -> None:
        sid = st["step_id"]
        is_parallel = st["type"] == "actions"
        calls = st["calls"] if is_parallel else [st]
        if self.pending:
            self._violate(
                sid,
                "action_while_pending",
                "%s issued while calls are still pending: %r"
                % ("actions" if is_parallel else "action", sorted(self.pending)),
            )
        if self.prev_marker not in ("thought", "backtrack"):
            self._violate(
                sid,
                "action_without_thought",
                "tool invocation is not immediately preceded by a thought",
            )
        self._record_calls(sid, calls)
        for call in calls:
            cid = call["call_id"]
            # Duplicate ids are tracked as violations but never overwrite an
            # existing pending/resolved slot.
            if cid not in self.pending and cid not in self.resolved:
                self.pending[cid] = {"tool": call["tool"], "step_id": sid}
        self.prev_marker = "action"

    def handle_observation(self, st: Dict[str, Any]) -> None:
        sid = st["step_id"]
        cid = st["call_id"]
        if cid in self.resolved:
            self._violate(
                sid,
                "duplicate_observation",
                "observation for call_id %r which already has an observation" % (cid,),
            )
        elif cid not in self.pending:
            self._violate(
                sid,
                "orphan_observation",
                "observation for unknown/non-pending call_id %r" % (cid,),
            )
        else:
            self.pending.pop(cid)
            self.resolved[cid] = sid
        # Error circuit breaker counts every error observation; any ok resets.
        if st["status"] == "error":
            self.error_streak += 1
            if self.error_streak == self.cfg["max_consecutive_errors"]:
                self.alerts.append({
                    "kind": "consecutive_errors",
                    "step_id": sid,
                    "count": self.error_streak,
                    "call_id": cid,
                })
        else:
            self.error_streak = 0

    def handle_backtrack(self, st: Dict[str, Any], live_stack: List[Dict[str, Any]]) -> None:
        sid = st["step_id"]
        if self.pending:
            self._violate(
                sid,
                "backtrack_while_pending",
                "backtrack issued while calls pending: %r" % (sorted(self.pending),),
            )
        anchor = find_anchor(st, live_stack)
        if anchor is None:
            self._violate(
                sid,
                "invalid_backtrack_target",
                "backtrack target is missing, already reverted, or not a thought",
            )
            return
        # Revert the whole branch: drop every live step above the anchor thought.
        anchor_pos = next(
            i for i, item in enumerate(live_stack) if item["step_id"] == anchor["step_id"]
        )
        del live_stack[anchor_pos + 1:]
        # A valid backtrack intervenes between steps: the next action is allowed
        # (anchor thought) and the next thought is not treated as consecutive.
        self.prev_marker = "backtrack"

    def handle_final(self, st: Dict[str, Any]) -> None:
        sid = st["step_id"]
        if self.pending:
            self._violate(
                sid,
                "unresolved_pending_calls",
                "final_answer issued while calls pending: %r" % (sorted(self.pending),),
            )
        if not self.ever_thought:
            self._violate(
                sid,
                "final_answer_without_thought",
                "final_answer issued without any preceding thought",
            )

    # -- end of trace ------------------------------------------------------- #
    def finalize(self) -> None:
        if self.pending:
            self._violate(
                None,
                "unclosed_pending_calls",
                "trace ends with unresolved call_ids: %r" % (sorted(self.pending),),
            )
        if self.cfg["require_final_answer"] and not self.final_done:
            self._violate(
                None,
                "missing_final_answer",
                "trace does not end with a final_answer",
            )


def find_anchor(backtrack_step: Dict[str, Any], live_stack: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Locate the anchor thought for a backtrack on the current live stack.

    Returns ``None`` when the target is unknown, already reverted, or not a
    ``thought`` step.
    """
    if "target_step_id" in backtrack_step:
        target_id = backtrack_step["target_step_id"]
        for item in live_stack:
            if item["step_id"] == target_id:
                return item if item["type"] == "thought" else None
        return None
    target_cp = backtrack_step["target_checkpoint"]
    for item in live_stack:
        if item.get("checkpoint_id") == target_cp:
            return item if item["type"] == "thought" else None
    return None


def validate_trace(steps: List[Dict[str, Any]], config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Validate *steps* against the full ReAct / Tool-Use state machine.

    Raises :class:`TraceSchemaError` for malformed config/schema; returns a
    report dict with lifecycle ``violations`` and ``loop_alerts`` otherwise.
    """
    cfg = _parse_config(config)
    _validate_steps_schema(steps)

    machine = _TraceMachine(cfg)
    live_stack: List[Dict[str, Any]] = []

    for st in steps:
        sid = st["step_id"]
        stype = st["type"]

        if machine.final_done:
            # Nothing may follow a final_answer; the trace is frozen afterwards.
            machine._violate(
                sid,
                "step_after_final_answer",
                "%s appended after final_answer" % (stype,),
            )
            continue

        if stype == "thought":
            machine.handle_thought(st)
            live_stack.append(st)

        elif stype in _ACTION_TYPES:
            machine.handle_action_step(st)
            live_stack.append(st)

        elif stype == "observation":
            machine.handle_observation(st)
            live_stack.append(st)

        elif stype == "backtrack":
            machine.handle_backtrack(st, live_stack)
            # The marker is never part of the surviving mainline stack.

        elif stype == "final_answer":
            machine.handle_final(st)
            machine.final_done = True
            live_stack.append(st)

    machine.finalize()

    return {
        "valid_trace": len(machine.violations) == 0,
        "violations": machine.violations,
        "loop_alerts": machine.alerts,
        "circuit_broken": len(machine.alerts) > 0,
        "total_steps": len(steps),
        "tool_calls_count": machine.tool_calls,
    }
