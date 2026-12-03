"""Tool-call parameter binding and case evaluation.

Implements strict type checking (booleans are not integers), finite-number
enforcement, recursive validation/filling of nested object/array schemas,
server-injected context isolation with override alerts, extra-parameter
policy, and depth/UTF-8 byte limiting for both raw and bound payloads.
"""
import copy
import json
import math

from .redact import validate_redact_paths, redact_payload


class BindSchemaError(ValueError):
    """Raised when a tool definition or case schema is invalid."""


ALLOWED_TYPES = ("string", "integer", "number", "boolean", "array", "object", "any")
INJECTION_POLICIES = ("reject", "strip")

DEFAULT_MAX_DEPTH = 8
DEFAULT_MAX_BYTES = 65536


def measure_payload(obj):
    """Return ``(depth, utf8_bytes)`` for a JSON-compatible value.

    Depth follows the contract: scalars depth 0, empty containers depth 1,
    non-empty containers ``1 + max(child depth)``.  Byte size is the UTF-8
    length of compact strict JSON; ``None`` when non-finite floats (or
    other non-serializable values) prevent serialization.
    """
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


def _error(code, path, message):
    return {"code": code, "path": path, "message": message}


def _check_non_finite(node, path, errors):
    """Recursively flag non-finite floats with dotted index/key paths."""
    if isinstance(node, float):
        if not math.isfinite(node):
            errors.append(_error("NON_FINITE_NUMBER", path, f"non-finite number is not allowed at {path}"))
    elif isinstance(node, dict):
        for key, child in node.items():
            child_path = f"{path}.{key}" if path else str(key)
            _check_non_finite(child, child_path, errors)
    elif isinstance(node, list):
        for index, child in enumerate(node):
            child_path = f"{path}.{index}" if path else str(index)
            _check_non_finite(child, child_path, errors)


def _enum_strict_match(value, enum):
    """Enum membership with strict type equality.

    ``True`` must not match ``1`` and ``False`` must not match ``0``;
    booleans are therefore compared by their exact type.
    """
    for candidate in enum:
        if type(value) is type(candidate) and value == candidate:
            return True
    return False


def _bind_value(value, schema, path, errors, inherited_allow_extra=False):
    """Validate (and enrich) one value against a nested/top-level schema.

    Returns the value to place in the bound payload (containers are
    rebuilt so nested defaults are filled and input containers are not
    aliased).  All problems are appended to ``errors`` with dotted paths.
    """
    stype = schema.get("type", "any")
    if stype not in ALLOWED_TYPES:  # pragma: no cover - guarded by schema validation
        raise BindSchemaError(f"unsupported parameter type {stype!r} at {path}")

    if value is None:
        if not schema.get("nullable", False):
            errors.append(_error("TYPE_MISMATCH", path, f"null is not allowed at {path}"))
        return value

    enriched = value
    if stype == "boolean":
        if not isinstance(value, bool):
            errors.append(_error("TYPE_MISMATCH", path, f"expected boolean at {path}"))
    elif stype == "integer":
        # bool is a subclass of int but must never be accepted as integer.
        if isinstance(value, bool) or not isinstance(value, int):
            errors.append(_error("TYPE_MISMATCH", path, f"expected integer at {path}"))
    elif stype == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(_error("TYPE_MISMATCH", path, f"expected number at {path}"))
    elif stype == "string":
        if not isinstance(value, str):
            errors.append(_error("TYPE_MISMATCH", path, f"expected string at {path}"))
    elif stype == "array":
        if not isinstance(value, list):
            errors.append(_error("TYPE_MISMATCH", path, f"expected array at {path}"))
        else:
            items_schema = schema.get("items")
            item_allow_extra = schema.get("allow_extra", inherited_allow_extra)
            if isinstance(items_schema, dict):
                enriched = [
                    _bind_value(element, items_schema, f"{path}.{index}", errors, item_allow_extra)
                    for index, element in enumerate(value)
                ]
            else:
                enriched = list(value)
    elif stype == "object":
        if not isinstance(value, dict):
            errors.append(_error("TYPE_MISMATCH", path, f"expected object at {path}"))
        elif "properties" not in schema or not isinstance(schema["properties"], dict):
            # Free-form object: no declared children to enforce.
            enriched = value
        else:
            properties = schema["properties"]
            object_allow_extra = schema.get("allow_extra", inherited_allow_extra)
            result = {}
            for key, child_value in value.items():
                child_path = f"{path}.{key}" if path else str(key)
                if key in properties:
                    result[key] = _bind_value(
                        child_value, properties[key], child_path, errors, object_allow_extra
                    )
                elif object_allow_extra:
                    result[key] = child_value
                else:
                    errors.append(_error(
                        "UNKNOWN_PARAM", child_path, f"undeclared object field {key!r} at {path}"
                    ))
            for key, child_schema in properties.items():
                if key in value:
                    continue
                child_path = f"{path}.{key}" if path else str(key)
                if "default" in child_schema:
                    result[key] = _bind_value(
                        copy.deepcopy(child_schema["default"]), child_schema, child_path,
                        errors, object_allow_extra,
                    )
                elif child_schema.get("required", False):
                    errors.append(_error(
                        "MISSING_REQUIRED", child_path, f"missing required field {key!r} at {path}"
                    ))
            enriched = result
    # stype == "any" keeps the value as-is.

    if "enum" in schema and not _enum_strict_match(value, schema["enum"]):
        errors.append(_error("ENUM_MISMATCH", path, f"value {value!r} is not in enum at {path}"))
    return enriched


def _validate_schema_shape(schema, where, inherited_allow_extra=False):
    """Recursively validate a parameter / nested schema definition."""
    if not isinstance(schema, dict):
        raise BindSchemaError(f"{where} must be a schema object")

    if "type" in schema:
        stype = schema["type"]
        if not isinstance(stype, str) or stype not in ALLOWED_TYPES:
            raise BindSchemaError(f"unsupported parameter type {stype!r} in {where}")

    for bool_key in ("required", "nullable", "injected", "allow_extra"):
        if bool_key in schema and not isinstance(schema[bool_key], bool):
            raise BindSchemaError(f"{where}.{bool_key} must be a boolean")

    if "enum" in schema:
        enum = schema["enum"]
        if not isinstance(enum, list) or not enum:
            raise BindSchemaError(f"{where}.enum must be a non-empty list")

    if "context_key" in schema:
        context_key = schema["context_key"]
        if not isinstance(context_key, str) or not context_key:
            raise BindSchemaError(f"{where}.context_key must be a non-empty string")
        if not schema.get("injected", False):
            raise BindSchemaError(f"{where}.context_key is allowed only when injected is true")

    if schema.get("injected", False) and "default" in schema:
        raise BindSchemaError(f"{where} is injected and must not define a default")

    child_allow_extra = schema.get("allow_extra", inherited_allow_extra)

    if "items" in schema:
        if not isinstance(schema["items"], dict):
            raise BindSchemaError(f"{where}.items must be a schema object")
        _validate_schema_shape(schema["items"], f"{where}.items", child_allow_extra)

    if "properties" in schema:
        properties = schema["properties"]
        if not isinstance(properties, dict):
            raise BindSchemaError(f"{where}.properties must be a mapping of field schemas")
        for field_name, field_schema in properties.items():
            _validate_schema_shape(
                field_schema, f"{where}.properties.{field_name}", child_allow_extra
            )

    if "default" in schema:
        default_errors = []
        _check_non_finite(schema["default"], where, default_errors)
        _bind_value(
            copy.deepcopy(schema["default"]), schema, where, default_errors, child_allow_extra
        )
        if default_errors:
            details = "; ".join(f"{e['code']}@{e['path']}: {e['message']}" for e in default_errors)
            raise BindSchemaError(f"default for {where} violates its spec ({details})")


def validate_tool(tool):
    """Validate a ToolSpec document; raises ``BindSchemaError`` on any defect."""
    if not isinstance(tool, dict):
        raise BindSchemaError("tool must be an object")
    name = tool.get("name")
    if not isinstance(name, str) or not name:
        raise BindSchemaError("tool.name must be a non-empty string")

    allow_extra = tool.get("allow_extra", False)
    if not isinstance(allow_extra, bool):
        raise BindSchemaError("tool.allow_extra must be a boolean")

    max_depth = tool.get("max_depth", DEFAULT_MAX_DEPTH)
    if isinstance(max_depth, bool) or not isinstance(max_depth, int) or max_depth < 1:
        raise BindSchemaError("tool.max_depth must be an integer >= 1")

    max_bytes = tool.get("max_bytes", DEFAULT_MAX_BYTES)
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
        raise BindSchemaError("tool.max_bytes must be an integer >= 1")

    params = tool.get("params")
    if not isinstance(params, list):
        raise BindSchemaError("tool.params must be a list")

    seen_names = set()
    for index, spec in enumerate(params):
        if not isinstance(spec, dict):
            raise BindSchemaError(f"tool.params[{index}] must be an object")
        param_name = spec.get("name")
        if not isinstance(param_name, str) or not param_name:
            raise BindSchemaError(f"tool.params[{index}].name must be a non-empty string")
        if param_name in seen_names:
            raise BindSchemaError(f"duplicate parameter name: {param_name!r}")
        seen_names.add(param_name)
        _validate_schema_shape(spec, f"parameter {param_name!r}", allow_extra)

    try:
        validate_redact_paths(tool.get("redact_paths", []))
    except ValueError as exc:
        raise BindSchemaError(str(exc)) from exc

    return tool


def _failure_result(tool_name, errors, alerts, raw_args):
    depth, bytes_size = measure_payload(raw_args)
    errors.sort(key=lambda e: (e["path"], e["code"]))
    return {
        "op": "bind",
        "tool_name": tool_name,
        "ok": False,
        "errors": errors,
        "security_alerts": alerts,
        "bound_args": None,
        "audit_args": None,
        "redacted_paths": [],
        "metrics": {"depth": depth, "bytes": bytes_size},
    }


def bind_tool_call(tool, raw_args, runtime_context=None, injection_policy="reject"):
    """Bind raw model arguments and server context against a tool signature."""
    validate_tool(tool)
    if not isinstance(raw_args, dict):
        raise BindSchemaError("raw_args must be a dict")
    if runtime_context is None:
        ctx = {}
    else:
        if not isinstance(runtime_context, dict):
            raise BindSchemaError("runtime_context must be a dict")
        ctx = runtime_context
    if injection_policy not in INJECTION_POLICIES:
        raise BindSchemaError(
            f"invalid injection_policy {injection_policy!r}; expected one of {INJECTION_POLICIES}"
        )

    tool_name = tool["name"]
    max_depth = tool.get("max_depth", DEFAULT_MAX_DEPTH)
    max_bytes = tool.get("max_bytes", DEFAULT_MAX_BYTES)
    tool_allow_extra = tool.get("allow_extra", False)
    rules = validate_redact_paths(tool.get("redact_paths", []))

    raw_depth, raw_bytes = measure_payload(raw_args)
    errors = []
    alerts = []

    # ---- Payload size limits on the raw model input -----------------------
    if raw_depth > max_depth:
        errors.append(_error(
            "MAX_DEPTH_EXCEEDED", "",
            f"raw_args depth {raw_depth} exceeds tool max_depth {max_depth}",
        ))
    if raw_bytes is not None and raw_bytes > max_bytes:
        errors.append(_error(
            "MAX_BYTES_EXCEEDED", "",
            f"raw_args UTF-8 size {raw_bytes} bytes exceeds tool max_bytes {max_bytes}",
        ))

    # ---- Server-injected context isolation ---------------------------------
    override_names = []
    for spec in tool["params"]:
        if spec.get("injected", False) and spec["name"] in raw_args:
            override_names.append(spec["name"])
            alerts.append({
                "code": "INJECTED_PARAM_OVERRIDE",
                "param": spec["name"],
                "policy": injection_policy,
            })
            if injection_policy == "reject":
                errors.append(_error(
                    "INJECTED_PARAM_OVERRIDE", spec["name"],
                    f"model arguments must not override server-injected parameter {spec['name']!r}",
                ))
    alerts.sort(key=lambda alert: alert["param"])

    if injection_policy == "strip" and override_names:
        # Documented strip behaviour: remove the spoofed keys from raw_args
        # and bind the injected parameters exclusively from runtime_context.
        for name in override_names:
            raw_args.pop(name, None)
    effective_raw = raw_args

    # ---- Declared parameters -----------------------------------------------
    bound = {}
    for spec in tool["params"]:
        name = spec["name"]
        injected = bool(spec.get("injected", False))
        required = bool(spec.get("required", injected))
        nullable = bool(spec.get("nullable", False))

        if name in effective_raw:
            value = effective_raw[name]
        elif injected:
            context_key = spec.get("context_key", name)
            if context_key in ctx:
                value = ctx[context_key]
            elif required:
                errors.append(_error(
                    "MISSING_INJECTED_CONTEXT", name,
                    f"missing runtime_context key {context_key!r} for injected parameter {name!r}",
                ))
                continue
            else:
                # Optional injected parameter with no context value: omit cleanly.
                continue
        elif "default" in spec:
            # Deep copy so mutable defaults can never alias the tool spec.
            value = copy.deepcopy(spec["default"])
        elif required:
            errors.append(_error(
                "MISSING_REQUIRED", name, f"missing required parameter {name!r}"
            ))
            continue
        else:
            continue

        if value is None:
            if not nullable:
                errors.append(_error(
                    "TYPE_MISMATCH", name, f"null is not allowed for parameter {name!r}"
                ))
                continue
            bound[name] = None
            continue

        _check_non_finite(value, name, errors)
        bound[name] = _bind_value(value, spec, name, errors, tool_allow_extra)

    # ---- Undeclared top-level parameters -----------------------------------
    declared_names = {spec["name"] for spec in tool["params"]}
    for key, value in effective_raw.items():
        if key in declared_names:
            continue
        if tool_allow_extra:
            _check_non_finite(value, key, errors)
            bound[key] = value
        else:
            errors.append(_error(
                "UNKNOWN_PARAM", key, f"undeclared parameter {key!r}"
            ))

    # ---- Limits on the final candidate payload (only if binding clean) -----
    bound_depth, bound_bytes = measure_payload(bound)
    if not errors:
        if bound_depth > max_depth:
            errors.append(_error(
                "MAX_DEPTH_EXCEEDED", "",
                f"bound_args depth {bound_depth} exceeds tool max_depth {max_depth}",
            ))
        if bound_bytes is not None and bound_bytes > max_bytes:
            errors.append(_error(
                "MAX_BYTES_EXCEEDED", "",
                f"bound_args UTF-8 size {bound_bytes} bytes exceeds tool max_bytes {max_bytes}",
            ))

    if errors:
        return _failure_result(tool_name, errors, alerts, raw_args)

    audit_args, redacted_paths = redact_payload(bound, rules)
    return {
        "op": "bind",
        "tool_name": tool_name,
        "ok": True,
        "errors": [],
        "security_alerts": alerts,
        "bound_args": bound,
        "audit_args": audit_args,
        "redacted_paths": redacted_paths,
        "metrics": {"depth": bound_depth, "bytes": bound_bytes},
    }


def _validate_batch_tools(tools):
    if not isinstance(tools, list):
        raise BindSchemaError("batch_bind.tools must be a list")
    registry = {}
    for index, tool in enumerate(tools):
        validate_tool(tool)
        tool_name = tool["name"]
        if tool_name in registry:
            raise BindSchemaError(f"duplicate tool name in batch tools: {tool_name!r}")
        registry[tool_name] = tool
    return registry


def evaluate_batch(tools, calls):
    """Evaluate a batch of tool calls against a tool registry."""
    registry = _validate_batch_tools(tools)
    if not isinstance(calls, list):
        raise BindSchemaError("batch_bind.calls must be a list")

    results, accepted, alert_count = [], 0, 0
    for index, item in enumerate(calls):
        if not isinstance(item, dict):
            raise BindSchemaError(f"batch_bind.calls[{index}] must be an object")
        call_id = item.get("call_id")
        tool_name = item.get("tool_name")
        if not isinstance(call_id, str):
            raise BindSchemaError(f"batch_bind.calls[{index}].call_id must be a string")
        if not isinstance(tool_name, str) or not tool_name:
            raise BindSchemaError(f"batch_bind.calls[{index}].tool_name must be a non-empty string")
        raw_args = item.get("raw_args", {})
        if not isinstance(raw_args, dict):
            raise BindSchemaError(f"call {call_id!r}: raw_args must be a dict")
        runtime_context = item.get("runtime_context")
        if runtime_context is not None and not isinstance(runtime_context, dict):
            raise BindSchemaError(f"call {call_id!r}: runtime_context must be a dict")
        policy = item.get("injection_policy", "reject")
        if policy not in INJECTION_POLICIES:
            raise BindSchemaError(f"call {call_id!r}: invalid injection_policy {policy!r}")

        tool = registry.get(tool_name)
        if tool is None:
            depth, bytes_size = measure_payload(raw_args)
            result = {
                "call_id": call_id,
                "tool_name": tool_name,
                "ok": False,
                "errors": [_error(
                    "UNKNOWN_TOOL", "", f"unknown tool {tool_name!r}"
                )],
                "security_alerts": [],
                "bound_args": None,
                "audit_args": None,
                "redacted_paths": [],
                "metrics": {"depth": depth, "bytes": bytes_size},
            }
        else:
            bound_result = bind_tool_call(tool, raw_args, runtime_context, policy)
            result = {"call_id": call_id, **{k: v for k, v in bound_result.items() if k != "op"}}

        accepted += 1 if result["ok"] else 0
        alert_count += len(result["security_alerts"])
        results.append(result)

    return {
        "op": "batch_bind",
        "calls": results,
        "summary": {
            "total": len(results),
            "accepted": accepted,
            "rejected": len(results) - accepted,
            "security_alerts": alert_count,
        },
    }


def evaluate_case(case, default_name="case"):
    """Evaluate a full case document; schema failures become ``valid: false``."""
    name = default_name
    try:
        if not isinstance(case, dict):
            raise BindSchemaError("case document must be an object")
        if isinstance(case.get("name"), str) and case["name"]:
            name = case["name"]
        operations = case.get("operations")
        if not isinstance(operations, list) or not operations:
            raise BindSchemaError("case must define a non-empty operations list")

        results = []
        for index, item in enumerate(operations):
            if not isinstance(item, dict):
                raise BindSchemaError(f"operations[{index}] must be an object")
            op = item.get("op")
            if op == "bind":
                results.append(bind_tool_call(
                    item.get("tool"),
                    item.get("raw_args"),
                    item.get("runtime_context"),
                    item.get("injection_policy", "reject"),
                ))
            elif op == "batch_bind":
                results.append(evaluate_batch(item.get("tools"), item.get("calls")))
            else:
                raise BindSchemaError(f"operations[{index}]: unsupported op {op!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
