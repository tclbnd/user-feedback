"""Basic RBAC policy evaluation and parameter check prototype."""
import re
from typing import Any, Dict, List


class ToolAclError(ValueError):
    """Raised on malformed RBAC configuration or operation inputs."""


def match_tool_pattern(pattern: str, tool_name: str) -> bool:
    return pattern == "*" or pattern == tool_name


def normalize_posix_path(path: str) -> str:
    return path


def validate_params(tool_cfg: Dict[str, Any], params: Dict[str, Any]) -> List[str]:
    violations: List[str] = []
    rules = tool_cfg.get("param_rules") or {}
    for name, rule in sorted(rules.items()):
        if name not in params:
            if rule.get("required"):
                violations.append(f"{name}:required")
            continue
        val = params[name]
        if "enum" in rule and val not in rule["enum"]:
            violations.append(f"{name}:enum")
        if "regex" in rule and (not isinstance(val, str) or re.search(rule["regex"], val) is None):
            violations.append(f"{name}:regex")
        if "allowed_domains" in rule:
            if not isinstance(val, str) or not any(d in val for d in rule["allowed_domains"]):
                violations.append(f"{name}:domain")
        if "posix_path_prefixes" in rule:
            if not isinstance(val, str) or not any(val.startswith(p) for p in rule["posix_path_prefixes"]):
                violations.append(f"{name}:path_prefix")
    return violations


def evaluate_policy(agent_roles: List[str], tool_name: str, tool_cfg: Dict[str, Any], action: str, policies: List[Dict[str, Any]]) -> Dict[str, Any]:
    role_set = set(agent_roles)
    matched: List[Dict[str, Any]] = []
    for p in policies:
        if ("*" in p["roles"] or role_set.intersection(p["roles"])) and any(match_tool_pattern(t, tool_name) for t in p["tools"]):
            acts = p.get("actions", ["*"])
            if "*" in acts or action in acts:
                matched.append(p)
    matched_ids = [p["id"] for p in matched]
    if not matched:
        return {"effect": "deny", "reason": "default_deny", "deciding_rule": None, "matched_rules": [], "approval_rule": None}
    first = matched[0]
    if first["effect"] == "allow":
        return {"effect": "allow", "reason": "explicit_allow", "deciding_rule": first["id"], "matched_rules": matched_ids, "approval_rule": None}
    if first["effect"] == "require_approval":
        return {"effect": "require_approval", "reason": "require_approval", "deciding_rule": first["id"], "matched_rules": matched_ids, "approval_rule": first}
    return {"effect": "deny", "reason": "explicit_deny", "deciding_rule": first["id"], "matched_rules": matched_ids, "approval_rule": None}
