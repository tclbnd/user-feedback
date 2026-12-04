"""Minimal baseline argument coercer."""


def _coerce_val(schema, val, path, errors):
    t = schema.get("type")
    if t == "integer":
        try:
            return int(float(val)), (0 if isinstance(val, int) else 1)
        except Exception:
            errors.append((path, "TYPE_ERROR"))
            return val, 0
    if t == "number":
        try:
            return float(val), (0 if isinstance(val, (int, float)) else 1)
        except Exception:
            errors.append((path, "TYPE_ERROR"))
            return val, 0
    if t == "boolean":
        return bool(val), (0 if isinstance(val, bool) else 1)
    if t == "string":
        return str(val), (0 if isinstance(val, str) else 1)
    if t == "array":
        if not isinstance(val, list):
            errors.append((path, "TYPE_ERROR"))
            return val, 0
        item_s = schema.get("items")
        out = []
        cost = 0
        for idx, x in enumerate(val):
            if item_s:
                nx, c = _coerce_val(item_s, x, f"{path}/{idx}", errors)
                out.append(nx)
                cost += c
            else:
                out.append(x)
        return out, cost
    if t == "object":
        if not isinstance(val, dict):
            errors.append((path, "TYPE_ERROR"))
            return val, 0
        props = schema.get("properties", {})
        out = dict(val)
        cost = 0
        for req in schema.get("required", []):
            if req not in out:
                errors.append((path, "REQUIRED"))
        for k, sub in props.items():
            if k in out:
                nv, c = _coerce_val(sub, out[k], f"{path}/{k}", errors)
                out[k] = nv
                cost += c
        return out, cost
    return val, 0


def coerce_arguments(schema, arguments, mode="coerce"):
    errors = []
    val, cost = _coerce_val(schema, arguments, "", errors)
    uniq = sorted(set(errors))
    if uniq:
        return {
            "op": "coerce",
            "ok": False,
            "coercions": 0,
            "value": None,
            "errors": [{"path": p, "code": c} for p, c in uniq],
        }
    return {"op": "coerce", "ok": True, "coercions": cost, "value": val, "errors": []}


def run_operations(operations):
    return [coerce_arguments(item["schema"], item["arguments"], item.get("mode", "coerce")) for item in operations]
