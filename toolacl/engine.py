"""Approval sandbox lifecycle and SHA-256 hash-chained audit engine.

The engine is intentionally zero-dependency and deterministic:

* every invoke / decide_approval / execute_approved operation appends one
  audit entry;
* entries are linked by ``prev_hash`` and self-sealed with
  ``entry_hash = sha256(prev_hash + ":" + canonical_json(eight payload
  fields))``;
* :func:`verify_audit_chain` performs a full-chain check and reports the
  earliest corrupted / broken index;
* approvals are single-use tickets with SoD, role-authorization and TTL
  enforcement.
"""
import copy
import hashlib
import json
import math
import hmac
import re
from typing import Any, Dict, List, Optional

from .policy import (
    EFFECTS,
    RISK_LEVELS,
    ToolAclError,
    evaluate_policy,
    match_tool_pattern,
    normalize_posix_path,
    validate_params,
)


GENESIS_HASH = "0" * 64

# The eight canonical payload fields; prev_hash and entry_hash are chain
# envelope fields and are mixed into the digest outside the JSON payload.
PAYLOAD_FIELDS: tuple = (
    "seq",
    "timestamp",
    "event_type",
    "actor",
    "tool",
    "action",
    "decision",
    "details",
)

_OP_NAMES = ("invoke", "decide_approval", "execute_approved", "verify_chain")


# ---------------------------------------------------------------------------
# Canonical JSON / hashing / chain verification
# ---------------------------------------------------------------------------

def canonical_payload(payload: Dict[str, Any]) -> str:
    """Compact, sorted-key, UTF-8 JSON of a payload mapping."""
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def compute_entry_hash(prev_hash: str, payload: Dict[str, Any]) -> str:
    """Compute ``sha256(prev_hash + ":" + canonical_payload)``."""
    body = canonical_payload(payload)
    return hashlib.sha256((prev_hash + ":" + body).encode("utf-8")).hexdigest()


def _entry_hash(prev_hash: str, payload: Dict[str, Any]) -> str:
    """Backwards-compatible internal alias."""
    return compute_entry_hash(prev_hash, payload)


def verify_audit_chain(entries: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Validate a hash-chained audit log.

    Checks, for every entry in order:

    1. contiguous ``seq == index``;
    2. ``prev_hash`` linkage to the previous entry's ``entry_hash``
       (genesis hash for index 0);
    3. recomputed ``entry_hash`` over the entry's ``prev_hash`` and the eight
       canonical payload fields.

    The whole chain is scanned and the *first* failing index is reported.
    Returns ``{"valid", "checked", "first_bad_index", "reason"}`` where
    ``checked`` is the total number of entries inspected.
    """
    if not isinstance(entries, list):
        return {"valid": False, "checked": 0, "first_bad_index": None, "reason": "chain_not_list"}

    total = len(entries)
    first_bad_index: Optional[int] = None
    first_reason: Optional[str] = None
    expected_prev = GENESIS_HASH

    for index, entry in enumerate(entries):
        reason: Optional[str] = None
        if not isinstance(entry, dict):
            reason = "malformed_entry"
        else:
            if entry.get("seq") != index:
                reason = "seq_mismatch"
            elif entry.get("prev_hash") != expected_prev:
                reason = "prev_hash_mismatch"
            else:
                payload = {field: entry.get(field) for field in PAYLOAD_FIELDS}
                stored_hash = entry.get("entry_hash")
                recomputed = compute_entry_hash(entry.get("prev_hash", ""), payload)
                if not isinstance(stored_hash, str) or not hmac.compare_digest(recomputed, stored_hash):
                    reason = "entry_hash_mismatch"

        if reason is not None and first_bad_index is None:
            first_bad_index = index
            first_reason = reason

        # Linkage anchor for the next record is the stored self-hash.
        if isinstance(entry, dict) and isinstance(entry.get("entry_hash"), str):
            expected_prev = entry["entry_hash"]
        else:
            expected_prev = None

    if first_bad_index is None:
        return {"valid": True, "checked": total, "first_bad_index": None, "reason": None}
    return {"valid": False, "checked": total, "first_bad_index": first_bad_index, "reason": first_reason}


# ---------------------------------------------------------------------------
# Case schema validation
# ---------------------------------------------------------------------------

def _is_real_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _require_str(value: Any, what: str, *, non_empty: bool = True) -> str:
    if not isinstance(value, str) or (non_empty and value == ""):
        raise ToolAclError(f"{what} must be a non-empty string")
    return value


def _validate_string_list(value: Any, what: str, *, non_empty: bool = True) -> List[str]:
    if not isinstance(value, list) or (non_empty and not value):
        raise ToolAclError(f"{what} must be a{' non-empty' if non_empty else ''} list of strings")
    out: List[str] = []
    for item in value:
        if not isinstance(item, str) or item == "":
            raise ToolAclError(f"{what} contains an invalid entry: {item!r}")
        out.append(item)
    return out


def validate_case_schema(case: Dict[str, Any]) -> None:
    """Validate the documented ``evaluate_case`` input schema.

    Raises :class:`ToolAclError` with a human-readable message on any
    structural / type / constraint violation.
    """
    if not isinstance(case, dict):
        raise ToolAclError("case must be a JSON object")

    agents = case.get("agents")
    if not isinstance(agents, dict) or not agents:
        raise ToolAclError("agents must be a non-empty object")
    for agent_id, agent in agents.items():
        if not isinstance(agent_id, str) or not isinstance(agent, dict):
            raise ToolAclError(f"agent {agent_id!r} must map to an object")
        roles = agent.get("roles")
        roles_list = _validate_string_list(roles, f"agents.{agent_id}.roles")
        if len(set(roles_list)) != len(roles_list):
            raise ToolAclError(f"agents.{agent_id}.roles must contain unique role names")

    tools = case.get("tools")
    if not isinstance(tools, dict) or not tools:
        raise ToolAclError("tools must be a non-empty object")
    for tool_id, tool_cfg in tools.items():
        if not isinstance(tool_id, str) or not isinstance(tool_cfg, dict):
            raise ToolAclError(f"tool {tool_id!r} must map to an object")
        risk = tool_cfg.get("risk")
        if risk not in RISK_LEVELS:
            raise ToolAclError(
                f"tools.{tool_id}.risk must be one of {list(RISK_LEVELS)}, got {risk!r}"
            )
        if "deny_unknown_params" in tool_cfg and not isinstance(tool_cfg["deny_unknown_params"], bool):
            raise ToolAclError(f"tools.{tool_id}.deny_unknown_params must be a boolean")
        rules = tool_cfg.get("param_rules")
        if rules is not None:
            if not isinstance(rules, dict):
                raise ToolAclError(f"tools.{tool_id}.param_rules must be an object")
            for param_name, rule in rules.items():
                if not isinstance(param_name, str) or not isinstance(rule, dict):
                    raise ToolAclError(f"tools.{tool_id}.param_rules.{param_name!r} is invalid")
                if "required" in rule and not isinstance(rule["required"], bool):
                    raise ToolAclError(f"param rule {param_name!r}: required must be a boolean")
                if "enum" in rule and not isinstance(rule["enum"], list):
                    raise ToolAclError(f"param rule {param_name!r}: enum must be a list")
                if "regex" in rule:
                    pattern = rule["regex"]
                    if not isinstance(pattern, str):
                        raise ToolAclError(f"param rule {param_name!r}: regex must be a string")
                    try:
                        re.compile(pattern)
                    except re.error as exc:
                        raise ToolAclError(f"param rule {param_name!r}: invalid regex: {exc}") from exc
                if "allowed_domains" in rule:
                    domains = _validate_string_list(
                        rule["allowed_domains"], f"param rule {param_name!r}.allowed_domains",
                        non_empty=False,
                    )
                    for domain in domains:
                        if domain == "*" or "*" in domain[1:-1] or domain.count("*") > 1:
                            raise ToolAclError(
                                f"param rule {param_name!r}: invalid domain entry {domain!r}"
                            )
                if "posix_path_prefixes" in rule:
                    prefixes = _validate_string_list(
                        rule["posix_path_prefixes"],
                        f"param rule {param_name!r}.posix_path_prefixes",
                        non_empty=False,
                    )
                    for prefix in prefixes:
                        try:
                            normalize_posix_path(prefix)
                        except ToolAclError as exc:
                            raise ToolAclError(
                                f"param rule {param_name!r}: invalid path prefix {prefix!r}: {exc}"
                            ) from exc

    policies = case.get("policies")
    if not isinstance(policies, list) or not policies:
        raise ToolAclError("policies must be a non-empty list")
    seen_ids = set()
    for index, policy in enumerate(policies):
        if not isinstance(policy, dict):
            raise ToolAclError(f"policies[{index}] must be an object")
        policy_id = policy.get("id")
        _require_str(policy_id, f"policies[{index}].id")
        if policy_id in seen_ids:
            raise ToolAclError(f"duplicate policy id: {policy_id!r}")
        seen_ids.add(policy_id)
        if policy.get("effect") not in EFFECTS:
            raise ToolAclError(
                f"policy {policy_id!r}: effect must be one of {list(EFFECTS)}"
            )
        _validate_string_list(policy.get("roles"), f"policy {policy_id!r}.roles")
        tool_patterns = _validate_string_list(policy.get("tools"), f"policy {policy_id!r}.tools")
        for pattern in tool_patterns:
            # Compilation raises ToolAclError on illegal wildcard placement.
            match_tool_pattern(pattern, "__toolacl_pattern_probe__")
        if "actions" in policy:
            _validate_string_list(policy["actions"], f"policy {policy_id!r}.actions",
                                  non_empty=False)
        if "risks" in policy:
            risks = _validate_string_list(policy["risks"], f"policy {policy_id!r}.risks",
                                          non_empty=False)
            for risk in risks:
                if risk != "*" and risk not in RISK_LEVELS:
                    raise ToolAclError(
                        f"policy {policy_id!r}.risks contains invalid risk {risk!r}"
                    )
        if "approver_roles" in policy:
            _validate_string_list(
                policy["approver_roles"], f"policy {policy_id!r}.approver_roles",
                non_empty=False,
            )
        if "approval_ttl_sec" in policy:
            ttl = policy["approval_ttl_sec"]
            if isinstance(ttl, bool) or not isinstance(ttl, int) or ttl < 1:
                raise ToolAclError(
                    f"policy {policy_id!r}.approval_ttl_sec must be an integer >= 1"
                )

    operations = case.get("operations")
    if not isinstance(operations, list) or not operations:
        raise ToolAclError("operations must be a non-empty list")

    last_now: Optional[float] = None
    for index, op in enumerate(operations):
        if not isinstance(op, dict):
            raise ToolAclError(f"operations[{index}] must be an object")
        kind = op.get("op")
        if kind not in _OP_NAMES:
            raise ToolAclError(f"operations[{index}]: unsupported op {kind!r}")

        if kind in ("invoke", "decide_approval", "execute_approved"):
            now = op.get("now")
            if not _is_real_number(now):
                raise ToolAclError(f"operations[{index}] ({kind}): now must be a finite non-negative number")
            if now < 0:
                raise ToolAclError(f"operations[{index}] ({kind}): now must be non-negative")
            if last_now is not None and now < last_now:
                raise ToolAclError(
                    f"operations[{index}] ({kind}): now {now} is earlier than previous "
                    f"timestamp {last_now}; now must be monotonically non-decreasing"
                )
            last_now = now

        if kind == "invoke":
            _require_str(op.get("agent_id"), f"operations[{index}].agent_id")
            _require_str(op.get("tool"), f"operations[{index}].tool")
            _require_str(op.get("action"), f"operations[{index}].action")
            params = op.get("params", {})
            if not isinstance(params, dict):
                raise ToolAclError(f"operations[{index}].params must be an object")
        elif kind == "decide_approval":
            _require_str(op.get("approval_id"), f"operations[{index}].approval_id")
            _require_str(op.get("approver_id"), f"operations[{index}].approver_id")
            if op.get("decision") not in ("approve", "reject"):
                raise ToolAclError(
                    f"operations[{index}].decision must be 'approve' or 'reject'"
                )
            if "comment" in op and op.get("comment") is not None and not isinstance(op["comment"], str):
                raise ToolAclError(f"operations[{index}].comment must be a string")
        elif kind == "execute_approved":
            _require_str(op.get("approval_id"), f"operations[{index}].approval_id")
            _require_str(op.get("agent_id"), f"operations[{index}].agent_id")
        elif kind == "verify_chain":
            tamper = op.get("tamper")
            if tamper is not None:
                if not isinstance(tamper, dict):
                    raise ToolAclError(f"operations[{index}].tamper must be an object")
                tindex = tamper.get("index")
                if isinstance(tindex, bool) or not isinstance(tindex, int) or tindex < 0:
                    raise ToolAclError(f"operations[{index}].tamper.index must be a non-negative integer")
                if not isinstance(tamper.get("field"), str) or tamper["field"] == "":
                    raise ToolAclError(f"operations[{index}].tamper.field must be a non-empty string")


# ---------------------------------------------------------------------------
# Sandbox
# ---------------------------------------------------------------------------

class ToolSandbox:
    """RBAC decision + parameter sandbox + approval workflow + audit chain."""

    def __init__(self, agents: Dict[str, Any], tools: Dict[str, Any], policies: List[Dict[str, Any]]):
        self.agents = agents if isinstance(agents, dict) else {}
        self.tools = tools if isinstance(tools, dict) else {}
        self.policies = policies if isinstance(policies, list) else []
        self.approvals: Dict[str, Dict[str, Any]] = {}
        self.audit_log: List[Dict[str, Any]] = []
        self._apr_seq = 0

    # -- audit -------------------------------------------------------------

    def _append_audit(
        self,
        now: Any,
        event_type: str,
        actor: str,
        tool: str,
        action: str,
        decision: str,
        details: Dict[str, Any],
    ) -> Dict[str, Any]:
        seq = len(self.audit_log)
        payload = {
            "seq": seq,
            "timestamp": now,
            "event_type": event_type,
            "actor": actor,
            "tool": tool,
            "action": action,
            "decision": decision,
            "details": details,
        }
        prev_hash = GENESIS_HASH if seq == 0 else self.audit_log[-1]["entry_hash"]
        entry_hash = compute_entry_hash(prev_hash, payload)
        entry = {**payload, "prev_hash": prev_hash, "entry_hash": entry_hash}
        self.audit_log.append(entry)
        return entry

    # -- invoke ------------------------------------------------------------

    def invoke(
        self,
        now: float,
        agent_id: str,
        tool: str,
        action: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if agent_id not in self.agents:
            raise ToolAclError(f"unknown agent_id: {agent_id!r}")
        if tool not in self.tools:
            raise ToolAclError(f"unknown tool: {tool!r}")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise ToolAclError("params must be a dictionary")

        agent_roles = (self.agents[agent_id] or {}).get("roles", []) or []
        policy_decision = evaluate_policy(
            agent_roles, tool, self.tools[tool], action, self.policies
        )

        violations: List[str] = []
        approval_id: Optional[str] = None
        expires_at: Optional[float] = None
        deciding_rule = policy_decision["deciding_rule"]

        if policy_decision["effect"] == "deny":
            # Deny (explicit or default) short-circuits before parameter
            # evaluation: no ticket is ever issued for a denied call.
            decision = "deny"
            reason = policy_decision["reason"]
        else:
            violations = validate_params(self.tools[tool], params)
            if violations:
                decision = "deny"
                reason = "param_violation"
                deciding_rule = None
            elif policy_decision["effect"] == "require_approval":
                rule = policy_decision["approval_rule"] or {}
                self._apr_seq += 1
                approval_id = f"apr-{self._apr_seq:04d}"
                ttl = rule.get("approval_ttl_sec", 300)
                if isinstance(ttl, bool) or not isinstance(ttl, int) or ttl < 1:
                    raise ToolAclError(
                        f"policy {rule.get('id')!r}: approval_ttl_sec must be an integer >= 1"
                    )
                expires_at = now + ttl
                self.approvals[approval_id] = {
                    "approval_id": approval_id,
                    "requester_id": agent_id,
                    "tool": tool,
                    "action": action,
                    "params": copy.deepcopy(params),
                    "status": "pending",
                    "approver_roles": list(rule.get("approver_roles", ["admin", "approver"])),
                    "approval_rule_id": rule.get("id"),
                    "created_at": now,
                    "expires_at": expires_at,
                    "executed": False,
                    "decided_by": None,
                    "decided_at": None,
                    "comment": None,
                }
                decision = "pending_approval"
                reason = "require_approval"
                deciding_rule = policy_decision["deciding_rule"]
            else:
                decision = "allow"
                reason = "explicit_allow"

        entry = self._append_audit(
            now,
            "invoke",
            agent_id,
            tool,
            action,
            decision,
            {
                "deciding_rule": deciding_rule,
                "reason": reason,
                "violations": violations,
                "approval_id": approval_id,
            },
        )

        return {
            "decision": decision,
            "reason": reason,
            "deciding_rule": deciding_rule,
            "matched_rules": policy_decision["matched_rules"],
            "violations": violations,
            "approval_id": approval_id,
            "expires_at": expires_at,
            "audit_seq": entry["seq"],
            "entry_hash": entry["entry_hash"],
        }

    # -- approval decision -------------------------------------------------

    def _approval_error_result(
        self,
        now: Any,
        approver_id: str,
        ticket: Optional[Dict[str, Any]],
        approval_id: str,
        error_code: str,
        status: str,
        *,
        requested_decision: Optional[str] = None,
    ) -> Dict[str, Any]:
        tool = ticket["tool"] if ticket is not None else ""
        action = requested_decision if requested_decision is not None else ""
        entry = self._append_audit(
            now,
            "decide_approval",
            approver_id,
            tool,
            action,
            "error",
            {"approval_id": approval_id, "error_code": error_code},
        )
        return {
            "ok": False,
            "status": status,
            "error_code": error_code,
            "approval_id": approval_id,
            "audit_seq": entry["seq"],
            "entry_hash": entry["entry_hash"],
        }

    def decide_approval(
        self,
        now: float,
        approval_id: str,
        approver_id: str,
        decision: str,
        comment: Optional[str] = None,
    ) -> Dict[str, Any]:
        if decision not in ("approve", "reject"):
            raise ToolAclError(f"invalid approval decision: {decision!r}")

        ticket = self.approvals.get(approval_id)
        if ticket is None:
            return self._approval_error_result(
                now, approver_id, None, approval_id,
                "approval_not_found", "error",
                requested_decision=decision,
            )

        # 1) Replay guard: a ticket already decided is consumed.
        if ticket["status"] in ("approved", "rejected"):
            return self._approval_error_result(
                now, approver_id, ticket, approval_id,
                "approval_already_consumed", ticket["status"],
                requested_decision=decision,
            )

        # 2) Validity window: expiry is terminal for the pending ticket.
        if now >= ticket["expires_at"]:
            ticket["status"] = "expired"
            return self._approval_error_result(
                now, approver_id, ticket, approval_id,
                "approval_expired", "expired",
                requested_decision=decision,
            )

        # 3) Separation of duties: the requester may not approve own call.
        if approver_id == ticket["requester_id"]:
            return self._approval_error_result(
                now, approver_id, ticket, approval_id,
                "sod_violation", ticket["status"],
                requested_decision=decision,
            )

        # 4) Role authorization against the issuing policy's approver roles.
        approver = self.agents.get(approver_id)
        approver_roles = set((approver or {}).get("roles") or [])
        required_roles = set(ticket.get("approver_roles") or [])
        if "*" not in required_roles and not (required_roles & approver_roles):
            return self._approval_error_result(
                now, approver_id, ticket, approval_id,
                "approver_unauthorized", ticket["status"],
                requested_decision=decision,
            )

        # 5) Valid decision: consume the approval decision (the ticket is
        #    still executable exactly once afterwards).
        new_status = "approved" if decision == "approve" else "rejected"
        ticket["status"] = new_status
        ticket["decided_by"] = approver_id
        ticket["decided_at"] = now
        ticket["comment"] = comment

        entry = self._append_audit(
            now,
            "decide_approval",
            approver_id,
            ticket["tool"],
            decision,
            new_status,
            {"approval_id": approval_id, "comment": comment},
        )
        return {
            "ok": True,
            "status": new_status,
            "error_code": None,
            "approval_id": approval_id,
            "audit_seq": entry["seq"],
            "entry_hash": entry["entry_hash"],
        }

    # -- approved execution ------------------------------------------------

    def _execution_error_result(
        self,
        now: Any,
        agent_id: str,
        ticket: Optional[Dict[str, Any]],
        approval_id: str,
        error_code: str,
    ) -> Dict[str, Any]:
        tool = ticket["tool"] if ticket is not None else ""
        action = ticket["action"] if ticket is not None else "execute"
        entry = self._append_audit(
            now,
            "execute_approved",
            agent_id,
            tool,
            action,
            "error",
            {"approval_id": approval_id, "error_code": error_code},
        )
        return {
            "ok": False,
            "status": "error",
            "error_code": error_code,
            "approval_id": approval_id,
            "audit_seq": entry["seq"],
            "entry_hash": entry["entry_hash"],
        }

    def execute_approved(
        self,
        now: float,
        approval_id: str,
        agent_id: str,
    ) -> Dict[str, Any]:
        ticket = self.approvals.get(approval_id)
        if ticket is None:
            return self._execution_error_result(
                now, agent_id, None, approval_id, "approval_not_found"
            )

        # Only the original requester may consume the approval ticket.
        if agent_id != ticket["requester_id"]:
            return self._execution_error_result(
                now, agent_id, ticket, approval_id, "requester_mismatch"
            )

        # Single-use redemption / replay guard.
        if ticket.get("executed"):
            return self._execution_error_result(
                now, agent_id, ticket, approval_id, "approval_already_executed"
            )

        if ticket["status"] == "rejected":
            return self._execution_error_result(
                now, agent_id, ticket, approval_id, "approval_rejected"
            )

        if ticket["status"] != "approved":
            error_code = (
                "approval_expired" if now >= ticket["expires_at"] else "approval_not_approved"
            )
            return self._execution_error_result(now, agent_id, ticket, approval_id, error_code)

        if now >= ticket["expires_at"]:
            return self._execution_error_result(
                now, agent_id, ticket, approval_id, "approval_expired"
            )

        ticket["executed"] = True
        ticket["executed_at"] = now
        entry = self._append_audit(
            now,
            "execute_approved",
            agent_id,
            ticket["tool"],
            ticket["action"],
            "executed",
            {"approval_id": approval_id},
        )
        return {
            "ok": True,
            "status": "executed",
            "error_code": None,
            "approval_id": approval_id,
            "audit_seq": entry["seq"],
            "entry_hash": entry["entry_hash"],
        }

    # -- chain verification ------------------------------------------------

    def verify_chain(self, tamper: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Verify the live chain, optionally against an isolated tampered copy.

        ``tamper = {"index": i, "field": name, "value": v}`` mutates a deep
        copy of the log only; the authoritative in-memory chain is untouched.
        """
        entries = copy.deepcopy(self.audit_log)
        if tamper is not None:
            if not isinstance(tamper, dict):
                raise ToolAclError("tamper descriptor must be an object")
            index = tamper.get("index")
            field = tamper.get("field")
            if isinstance(index, bool) or not isinstance(index, int):
                raise ToolAclError("tamper.index must be an integer")
            if index < 0 or index >= len(entries):
                raise ToolAclError(
                    f"tamper.index {index} out of range for chain length {len(entries)}"
                )
            if not isinstance(field, str) or field == "":
                raise ToolAclError("tamper.field must be a non-empty string")
            entries[index][field] = tamper.get("value")

        result = verify_audit_chain(entries)
        return {**result, "total_entries": len(entries)}


# ---------------------------------------------------------------------------
# Case runner (CLI / programmatic entry point)
# ---------------------------------------------------------------------------

def evaluate_case(case: Any, default_name: str = "case") -> Dict[str, Any]:
    """Execute a declarative case document and return the report envelope.

    A schema/engine :class:`ToolAclError` yields
    ``{"name", "valid": False, "error", "results": []}``; all operational
    security outcomes (denials, approval errors, tamper detection) are reported
    inside ``results`` and never invalidate the case itself.
    """
    name = (
        case.get("name")
        if isinstance(case, dict) and isinstance(case.get("name"), str)
        else default_name
    )
    try:
        validate_case_schema(case)
        sandbox = ToolSandbox(case["agents"], case["tools"], case["policies"])
        results: List[Dict[str, Any]] = []

        for op in case["operations"]:
            kind = op.get("op")
            if kind == "invoke":
                out = sandbox.invoke(
                    op["now"],
                    op["agent_id"],
                    op["tool"],
                    op["action"],
                    op.get("params") or {},
                )
            elif kind == "decide_approval":
                out = sandbox.decide_approval(
                    op["now"],
                    op["approval_id"],
                    op["approver_id"],
                    op["decision"],
                    op.get("comment"),
                )
            elif kind == "execute_approved":
                out = sandbox.execute_approved(
                    op["now"],
                    op["approval_id"],
                    op["agent_id"],
                )
            elif kind == "verify_chain":
                out = sandbox.verify_chain(op.get("tamper"))
            else:  # pragma: no cover - schema validation rejects this
                raise ToolAclError(f"unsupported op: {kind!r}")
            results.append({"op": kind, **out})

        return {"name": name, "valid": True, "error": None, "results": results}
    except ToolAclError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}

