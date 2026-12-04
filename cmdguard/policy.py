"""Basic command audit policy prototype."""
import posixpath
from .lexer import GuardSchemaError, tokenize_command


def resolve_workspace_path(raw_path, workspace_root, cwd=None, symlinks=None):
    base = cwd or workspace_root
    joined = raw_path if raw_path.startswith("/") else posixpath.join(base, raw_path)
    norm = posixpath.normpath(joined)
    return {"ok": True, "resolved": norm, "error": None}


def audit_command(policy, command, cwd=None, env=None):
    tok = tokenize_command(command, env, policy.get("allowed_env_keys", []))
    argv = tok["argv"]
    if not argv:
        return {"decision": "deny", "command": None, "argv": [], "resolved_paths": [], "reasons": ["EMPTY_COMMAND"]}
    if argv[0] not in policy.get("commands", {}):
        return {"decision": "deny", "command": argv[0], "argv": argv, "resolved_paths": [], "reasons": ["COMMAND_NOT_ALLOWED"]}
    root = posixpath.normpath(policy["workspace_root"])
    paths = [resolve_workspace_path(a, root, cwd)["resolved"] for a in argv[1:] if not a.startswith("-")]
    return {"decision": "allow", "command": argv[0], "argv": argv, "resolved_paths": paths, "reasons": []}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) and case.get("name") else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise GuardSchemaError("case must be an object with operations list")
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict):
                raise GuardSchemaError("operation must be an object")
            kind = op.get("op")
            if kind == "audit":
                res = audit_command(op["policy"], op["command"], op.get("cwd"), op.get("env"))
                results.append({"op": "audit", **res})
            elif kind == "audit_batch":
                items = []
                for c in op["commands"]:
                    r = audit_command(op["policy"], c["command"], c.get("cwd"), c.get("env"))
                    items.append({"id": c["id"], **r})
                results.append({"op": "audit_batch", "results": items, "summary": {"total": len(items), "allow": sum(1 for x in items if x["decision"] == "allow"), "require_approval": sum(1 for x in items if x["decision"] == "require_approval"), "deny": sum(1 for x in items if x["decision"] == "deny")}})
            else:
                raise GuardSchemaError(f"unsupported op: {kind!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
