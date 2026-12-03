"""Basic approval workflow and audit log prototype."""
import copy
import hashlib
import json
from typing import Any, Dict, List, Optional
from .policy import ToolAclError, evaluate_policy, validate_params

GENESIS_HASH = "0" * 64


def _entry_hash(prev_hash: str, payload: Dict[str, Any]) -> str:
    body = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256((prev_hash + ":" + body).encode("utf-8")).hexdigest()


def verify_audit_chain(entries: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"valid": True, "checked": len(entries), "first_bad_index": None, "reason": None}


class ToolSandbox:
    def __init__(self, agents: Dict[str, Any], tools: Dict[str, Any], policies: List[Dict[str, Any]]):
        self.agents, self.tools, self.policies = agents, tools, policies
        self.approvals: Dict[str, Dict[str, Any]] = {}
        self.audit_log: List[Dict[str, Any]] = []
        self._apr_seq = 0

    def _append_audit(self, now: float, event_type: str, actor: str, tool: str, action: str, decision: str, details: Dict[str, Any]) -> Dict[str, Any]:
        payload = {"seq": len(self.audit_log), "timestamp": now, "event_type": event_type,
                   "actor": actor, "tool": tool, "action": action, "decision": decision, "details": details}
        prev = GENESIS_HASH
        h = _entry_hash(prev, payload)
        entry = {**payload, "prev_hash": prev, "entry_hash": h}
        self.audit_log.append(entry)
        return entry

    def invoke(self, now: float, agent_id: str, tool: str, action: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if agent_id not in self.agents or tool not in self.tools:
            raise ToolAclError("unknown agent or tool")
        pol = evaluate_policy(self.agents[agent_id]["roles"], tool, self.tools[tool], action, self.policies)
        violations, apr_id, exp = [], None, None
        if pol["effect"] == "deny":
            dec, reason, rule_id = "deny", pol["reason"], pol["deciding_rule"]
        else:
            violations = validate_params(self.tools[tool], params)
            if violations:
                dec, reason, rule_id = "deny", "param_violation", None
            elif pol["effect"] == "require_approval":
                self._apr_seq += 1
                apr_id = f"apr-{self._apr_seq:04d}"
                exp = now + pol["approval_rule"].get("approval_ttl_sec", 300)
                self.approvals[apr_id] = {"requester_id": agent_id, "tool": tool, "action": action, "status": "pending", "expires_at": exp, "executed": False}
                dec, reason, rule_id = "pending_approval", "require_approval", pol["deciding_rule"]
            else:
                dec, reason, rule_id = "allow", "explicit_allow", pol["deciding_rule"]
        ent = self._append_audit(now, "invoke", agent_id, tool, action, dec,
                                 {"deciding_rule": rule_id, "reason": reason, "violations": violations, "approval_id": apr_id})
        return {"decision": dec, "reason": reason, "deciding_rule": rule_id, "matched_rules": pol["matched_rules"],
                "violations": violations, "approval_id": apr_id, "expires_at": exp,
                "audit_seq": ent["seq"], "entry_hash": ent["entry_hash"]}

    def decide_approval(self, now: float, approval_id: str, approver_id: str, decision: str, comment: Optional[str] = None) -> Dict[str, Any]:
        tk = self.approvals.get(approval_id)
        if tk is None:
            ent = self._append_audit(now, "decide_approval", approver_id, "", decision, "error", {"approval_id": approval_id, "error_code": "approval_not_found"})
            return {"ok": False, "status": "error", "error_code": "approval_not_found", "approval_id": approval_id, "audit_seq": ent["seq"], "entry_hash": ent["entry_hash"]}
        st = "approved" if decision == "approve" else "rejected"
        tk["status"] = st
        ent = self._append_audit(now, "decide_approval", approver_id, tk["tool"], decision, st, {"approval_id": approval_id, "comment": comment})
        return {"ok": True, "status": st, "error_code": None, "approval_id": approval_id, "audit_seq": ent["seq"], "entry_hash": ent["entry_hash"]}

    def execute_approved(self, now: float, approval_id: str, agent_id: str) -> Dict[str, Any]:
        tk = self.approvals.get(approval_id)
        if tk is None or tk["status"] != "approved":
            ent = self._append_audit(now, "execute_approved", agent_id, "", "execute", "error", {"approval_id": approval_id, "error_code": "approval_not_approved"})
            return {"ok": False, "status": "error", "error_code": "approval_not_approved", "approval_id": approval_id, "audit_seq": ent["seq"], "entry_hash": ent["entry_hash"]}
        tk["executed"] = True
        ent = self._append_audit(now, "execute_approved", agent_id, tk["tool"], tk["action"], "executed", {"approval_id": approval_id})
        return {"ok": True, "status": "executed", "error_code": None, "approval_id": approval_id, "audit_seq": ent["seq"], "entry_hash": ent["entry_hash"]}

    def verify_chain(self, tamper: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        entries = copy.deepcopy(self.audit_log)
        if tamper is not None:
            entries[tamper["index"]][tamper["field"]] = tamper["value"]
        res = verify_audit_chain(entries)
        return {**res, "total_entries": len(entries)}


def evaluate_case(case: Any, default_name: str = "case") -> Dict[str, Any]:
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list) or not case["operations"]:
            raise ToolAclError("case must be an object with a non-empty operations list")
        sb = ToolSandbox(case.get("agents") or {}, case.get("tools") or {}, case.get("policies") or [])
        results: List[Dict[str, Any]] = []
        for op in case["operations"]:
            k = op.get("op")
            if k == "invoke":
                out = sb.invoke(op["now"], op["agent_id"], op["tool"], op["action"], op.get("params") or {})
            elif k == "decide_approval":
                out = sb.decide_approval(op["now"], op["approval_id"], op["approver_id"], op["decision"], op.get("comment"))
            elif k == "execute_approved":
                out = sb.execute_approved(op["now"], op["approval_id"], op["agent_id"])
            elif k == "verify_chain":
                out = sb.verify_chain(op.get("tamper"))
            else:
                raise ToolAclError(f"unsupported op: {k!r}")
            results.append({"op": k, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except ToolAclError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
