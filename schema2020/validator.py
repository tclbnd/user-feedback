"""Basic shallow JSON Schema Draft-07 style validator prototype."""


class SchemaError(ValueError):
    """Raised on schema errors."""


def _matches_type(val, t):
    if t == "null":
        return val is None
    if t == "boolean":
        return isinstance(val, bool)
    if t == "integer":
        return isinstance(val, int)
    if t == "number":
        return isinstance(val, (int, float))
    if t == "string":
        return isinstance(val, str)
    if t == "array":
        return isinstance(val, list)
    if t == "object":
        return isinstance(val, dict)
    return False


def _resolve_local_ref(root, ref):
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return {}
    cur = root
    for part in ref[2:].split("/"):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return {}
    return cur if isinstance(cur, dict) else {}


def _check(schema, inst, root):
    if isinstance(schema, bool):
        return (True, None, set()) if schema else (False, "false schema", set())
    if not isinstance(schema, dict):
        raise SchemaError("schema must be dict or bool")
    if "$ref" in schema:
        target = _resolve_local_ref(root, schema["$ref"])
        return _check(target, inst, root)

    if "type" in schema:
        ts = [schema["type"]] if isinstance(schema["type"], str) else schema["type"]
        if not any(_matches_type(inst, t) for t in ts):
            return False, f"type mismatch (expected {schema['type']})", set()

    if isinstance(inst, (int, float)):
        if "minimum" in schema and inst < schema["minimum"]:
            return False, "below minimum", set()
        if "maximum" in schema and inst > schema["maximum"]:
            return False, "above maximum", set()
    if isinstance(inst, str):
        if "minLength" in schema and len(inst) < schema["minLength"]:
            return False, "shorter than minLength", set()
        if "maxLength" in schema and len(inst) > schema["maxLength"]:
            return False, "longer than maxLength", set()

    eval_props = set()
    if isinstance(inst, dict):
        for req in schema.get("required", ()):
            if req not in inst:
                return False, f"missing required {req!r}", set()
        for k, sub in schema.get("properties", {}).items():
            if k in inst:
                ok, err, _ = _check(sub, inst[k], root)
                if not ok:
                    return False, err, set()
                eval_props.add(k)
    return True, None, eval_props


def validate_instance(schema, instance, registry=None):
    ok, err, props = _check(schema, instance, schema)
    return {
        "valid": ok,
        "evaluated_properties": sorted(props) if ok and isinstance(instance, dict) else None,
        "evaluated_items": None,
        "error": err,
    }


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        schema = case["schema"]
        results, valid_count = [], 0
        for item in case.get("instances", []):
            res = validate_instance(schema, item["data"], registry=case.get("registry"))
            if res["valid"]:
                valid_count += 1
            results.append({"id": item["id"], **res})
        return {"name": name, "schema_valid": True, "error": None, "total": len(results), "valid_count": valid_count, "results": results}
    except Exception as exc:
        return {"name": name, "schema_valid": False, "error": str(exc), "total": 0, "valid_count": 0, "results": []}
