"""Compare tool parameter schemas and check tool call arguments."""

TYPES = ("null", "boolean", "object", "array", "number", "string", "integer")


class CaseError(ValueError):
    """Invalid input document."""


def _check_schema(schema, where):
    if not isinstance(schema, dict):
        raise CaseError(f"{where}: schema must be an object")
    if schema.get("type") is not None and schema["type"] not in TYPES:
        raise CaseError(f"{where}: unknown type")
    for name, sub in schema.get("properties", {}).items():
        _check_schema(sub, f"{where}.{name}")


def validate(doc):
    if not isinstance(doc, dict) or not doc.get("name"):
        raise CaseError("expected a named case")
    for key in ("old_schema", "new_schema"):
        _check_schema(doc.get(key), key)
        if doc[key].get("type") != "object":
            raise CaseError(f"{key}: root type must be object")
    calls = doc.get("calls")
    if not isinstance(calls, list) or any(not isinstance(c, dict) or not c.get("id") or "args" not in c for c in calls):
        raise CaseError("calls must be a list of {id, args} objects")
    return doc["name"], doc["old_schema"], doc["new_schema"], calls


def diff_schemas(old, new):
    changes = []
    old_props, new_props = old.get("properties", {}), new.get("properties", {})
    new_req = set(new.get("required", []))
    for name in new_props:
        if name not in old_props:
            kind = ("REQUIRED_ADDED", "BREAKING") if name in new_req else ("PROPERTY_ADDED", "COMPATIBLE")
            changes.append(("/properties/" + name, *kind))
    for name, sub in old_props.items():
        path = "/properties/" + name
        new_enum = new_props.get(name, {}).get("enum")
        if name not in new_props:
            changes.append((path, "PROPERTY_REMOVED", "COMPATIBLE"))
        elif "enum" in sub and new_enum and any(v not in new_enum for v in sub["enum"]):
            changes.append((path, "ENUM_VALUE_REMOVED", "BREAKING"))
    changes.sort()
    return [{"path": p, "kind": k, "level": lv} for p, k, lv in changes]


def _type_ok(name, v):
    return {"null": v is None, "boolean": isinstance(v, bool), "object": isinstance(v, dict),
            "array": isinstance(v, list), "string": isinstance(v, str),
            "number": isinstance(v, (int, float)), "integer": isinstance(v, int)}[name]


def check_value(schema, v, path, errors):
    if schema.get("type") and not _type_ok(schema["type"], v):
        errors.append((path, "TYPE_MISMATCH"))
        return
    if "enum" in schema and v not in schema["enum"]:
        errors.append((path, "ENUM_MISMATCH"))
    if isinstance(v, (int, float)):
        if ("minimum" in schema and v < schema["minimum"]) or ("maximum" in schema and v > schema["maximum"]):
            errors.append((path, "OUT_OF_RANGE"))
    if isinstance(v, dict):
        for name in schema.get("required", []):
            if name not in v:
                errors.append((path + "/" + name, "REQUIRED_MISSING"))
        for name, sub in schema.get("properties", {}).items():
            if name in v:
                check_value(sub, v[name], path + "/" + name, errors)
    if "oneOf" in schema and all(_errors(branch, v) for branch in schema["oneOf"]):
        errors.append((path, "NO_ONEOF_MATCH"))


def _errors(schema, v):
    found = []
    check_value(schema, v, "", found)
    return found


def fill_defaults(schema, v):
    if isinstance(v, dict):
        for name, sub in schema.get("properties", {}).items():
            if name not in v and "default" in sub:
                v[name] = sub["default"]
            if name in v:
                fill_defaults(sub, v[name])


def evaluate_case(doc):
    name, old, new, calls = validate(doc)
    changes = diff_schemas(old, new)
    levels = {c["level"] for c in changes}
    verdict = "BREAKING" if "BREAKING" in levels else ("COMPATIBLE" if changes else "IDENTICAL")
    results = []
    for call in calls:
        args = call["args"]
        fill_defaults(new, args)
        errors = sorted(set(_errors(new, args)))
        found = [{"path": p, "code": c} for p, c in errors]
        results.append({"id": call["id"], "ok": not errors, "errors": found, "args": None if errors else args})
    return {"name": name, "valid": True, "error": None, "verdict": verdict, "changes": changes, "calls": results}
