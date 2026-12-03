"""Tool-call parameter binding and case evaluation."""
import json

from .redact import redact_payload


class BindSchemaError(ValueError):
    """Raised when a tool definition or case schema is invalid."""


def measure_payload(obj):
    """Return (depth, utf8_bytes) for a JSON-compatible value."""
    def _depth(node):
        if isinstance(node, dict):
            return 1 if not node else 1 + max(_depth(v) for v in node.values())
        if isinstance(node, list):
            return 1 if not node else 1 + max(_depth(v) for v in node)
        return 0

    try:
        size = len(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError):
        size = None
    return _depth(obj), size


def _type_matches(value, expected):
    if expected == "any":
        return True
    mapping = {"string": str, "boolean": bool, "integer": int, "number": (int, float), "array": list, "object": dict}
    return isinstance(value, mapping[expected]) if expected in mapping else False


def bind_tool_call(tool, raw_args, runtime_context=None, injection_policy="reject"):
    """Bind raw model arguments and server context against a tool signature."""
    if not isinstance(tool, dict) or not isinstance(tool.get("name"), str) or not tool["name"]:
        raise BindSchemaError("tool must be a dict with non-empty name")
    if not isinstance(raw_args, dict):
        raise BindSchemaError("raw_args must be a dict")
    ctx = {} if runtime_context is None else runtime_context
    if not isinstance(ctx, dict) or not isinstance(tool.get("params"), list):
        raise BindSchemaError("invalid runtime_context or tool.params")

    errors, bound = [], {}
    for spec in tool["params"]:
        name = spec["name"]
        injected = bool(spec.get("injected", False))
        required = bool(spec.get("required", injected))
        if name in raw_args:
            val = raw_args[name]
        elif injected:
            ctx_key = spec.get("context_key", name)
            if ctx_key in ctx:
                val = ctx[ctx_key]
            elif required:
                errors.append({"code": "MISSING_INJECTED_CONTEXT", "path": name, "message": f"missing context {ctx_key}"})
                continue
            else:
                continue
        elif "default" in spec:
            val = spec["default"]
        elif required:
            errors.append({"code": "MISSING_REQUIRED", "path": name, "message": f"missing required parameter {name}"})
            continue
        else:
            continue

        if val is None and not spec.get("nullable", False):
            errors.append({"code": "TYPE_MISMATCH", "path": name, "message": f"null not allowed for {name}"})
        elif val is not None and not _type_matches(val, spec.get("type", "any")):
            errors.append({"code": "TYPE_MISMATCH", "path": name, "message": f"expected {spec.get('type')}"})
        elif val is not None and "enum" in spec and val not in spec["enum"]:
            errors.append({"code": "ENUM_MISMATCH", "path": name, "message": f"value not in enum for {name}"})
        else:
            bound[name] = val

    if errors:
        errors.sort(key=lambda e: (e["path"], e["code"], e["message"]))
        d, b = measure_payload(raw_args)
        return {"op": "bind", "tool_name": tool["name"], "ok": False, "errors": errors, "security_alerts": [],
                "bound_args": None, "audit_args": None, "redacted_paths": [], "metrics": {"depth": d, "bytes": b}}

    audit_args, redacted_paths = redact_payload(bound, tool.get("redact_paths", []))
    d, b = measure_payload(bound)
    return {"op": "bind", "tool_name": tool["name"], "ok": True, "errors": [], "security_alerts": [],
            "bound_args": bound, "audit_args": audit_args, "redacted_paths": redacted_paths, "metrics": {"depth": d, "bytes": b}}


def evaluate_batch(tools, calls):
    """Evaluate a batch of tool calls against a tool registry."""
    if not isinstance(tools, list) or not isinstance(calls, list):
        raise BindSchemaError("tools and calls must be lists")
    registry = {t["name"]: t for t in tools}
    results, accepted, alerts = [], 0, 0
    for item in calls:
        cid, tname, rargs = item["call_id"], item["tool_name"], item.get("raw_args", {})
        tool = registry.get(tname)
        if tool is None:
            d, b = measure_payload(rargs)
            res = {"call_id": cid, "tool_name": tname, "ok": False,
                   "errors": [{"code": "UNKNOWN_TOOL", "path": "", "message": f"unknown tool {tname}"}],
                   "security_alerts": [], "bound_args": None, "audit_args": None,
                   "redacted_paths": [], "metrics": {"depth": d, "bytes": b}}
        else:
            raw = bind_tool_call(tool, rargs, item.get("runtime_context"), item.get("injection_policy", "reject"))
            res = {"call_id": cid, **{k: v for k, v in raw.items() if k != "op"}}
        accepted += 1 if res["ok"] else 0
        alerts += len(res["security_alerts"])
        results.append(res)
    return {"op": "batch_bind", "calls": results,
            "summary": {"total": len(results), "accepted": accepted, "rejected": len(results) - accepted, "security_alerts": alerts}}


def evaluate_case(case, default_name="case"):
    """Evaluate a full case document."""
    name = case["name"] if isinstance(case, dict) and isinstance(case.get("name"), str) and case["name"] else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list) or not case["operations"]:
            raise BindSchemaError("case must define a non-empty operations list")
        results = []
        for item in case["operations"]:
            op = item.get("op")
            if op == "bind":
                results.append(bind_tool_call(item.get("tool"), item.get("raw_args"), item.get("runtime_context"), item.get("injection_policy", "reject")))
            elif op == "batch_bind":
                results.append(evaluate_batch(item.get("tools"), item.get("calls")))
            else:
                raise BindSchemaError(f"unsupported op: {op}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
