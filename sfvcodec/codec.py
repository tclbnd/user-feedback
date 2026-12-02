"""Basic structured HTTP field values codec."""
import base64

VALID_FIELD_TYPES = frozenset(("list", "dictionary", "item"))


class SfvError(ValueError):
    """Raised on structured field parsing or serialization errors."""


def _parse_bare_item(raw):
    text = raw.strip()
    if not text:
        raise SfvError("empty bare item")
    if text.startswith('"') and text.endswith('"') and len(text) >= 2:
        inner = text[1:-1]
        out = []
        i = 0
        while i < len(inner):
            if inner[i] == "\\" and i + 1 < len(inner):
                out.append(inner[i + 1])
                i += 2
            else:
                out.append(inner[i])
                i += 1
        return {"type": "string", "value": "".join(out)}
    if text.startswith(":") and text.endswith(":") and len(text) >= 2:
        payload = text[1:-1]
        try:
            base64.b64decode(payload)
        except Exception as exc:
            raise SfvError(f"invalid base64: {exc}") from exc
        return {"type": "binary", "value": payload}
    if text in ("?1", "?0"):
        return {"type": "boolean", "value": text == "?1"}
    if text[0] in "-+0123456789.":
        if "." in text:
            try:
                num = float(text)
            except ValueError as exc:
                raise SfvError(f"invalid decimal: {text!r}") from exc
            return {"type": "decimal", "value": str(num)}
        try:
            return {"type": "integer", "value": int(text)}
        except ValueError as exc:
            raise SfvError(f"invalid integer: {text!r}") from exc
    return {"type": "token", "value": text}


def _parse_params(parts):
    params = []
    for part in parts:
        chunk = part.strip()
        if not chunk:
            continue
        if "=" in chunk:
            k, v = chunk.split("=", 1)
            params.append([k.strip(), _parse_bare_item(v)])
        else:
            params.append([chunk, {"type": "boolean", "value": True}])
    return params


def _parse_item(raw):
    parts = raw.split(";")
    bare = _parse_bare_item(parts[0])
    params = _parse_params(parts[1:])
    return {"kind": "item", "value": bare, "params": params}


def _parse_member(raw):
    text = raw.strip()
    if text.startswith("(") and ")" in text:
        close_idx = text.rfind(")")
        body = text[1:close_idx].strip()
        tail = text[close_idx + 1:]
        items = [_parse_item(tok) for tok in body.split()] if body else []
        params = _parse_params(tail.split(";")[1:]) if ";" in tail else []
        return {"kind": "inner_list", "items": items, "params": params}
    return _parse_item(text)


def _serialize_bare_item(bare):
    if not isinstance(bare, dict):
        raise SfvError("bare item must be a dict")
    btype = bare.get("type")
    val = bare.get("value")
    if btype == "integer":
        return str(int(val))
    if btype == "decimal":
        return str(float(val))
    if btype == "string":
        escaped = str(val).replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    if btype == "token":
        return str(val)
    if btype == "binary":
        return f":{val}:"
    if btype == "boolean":
        return "?1" if val else "?0"
    raise SfvError(f"unsupported bare item type: {btype!r}")


def _serialize_params(params):
    if not params:
        return ""
    return "".join(f";{k}={_serialize_bare_item(v)}" for k, v in params)


def _serialize_member(node):
    kind = node.get("kind")
    if kind == "item":
        return _serialize_bare_item(node["value"]) + _serialize_params(node.get("params", []))
    if kind == "inner_list":
        inner = " ".join(_serialize_member(it) for it in node.get("items", []))
        return f"({inner}){_serialize_params(node.get('params', []))}"
    raise SfvError(f"unsupported member kind: {kind!r}")


def parse_field(field_type, raw=None, lines=None):
    """Parse a structured HTTP field value string."""
    if field_type not in VALID_FIELD_TYPES:
        raise SfvError(f"unsupported field_type: {field_type!r}")
    if raw is None and lines is not None:
        raw = ",".join(lines)
    if not isinstance(raw, str):
        raise SfvError("raw field must be a string")
    text = raw.strip()
    if not text:
        if field_type in ("list", "dictionary"):
            return []
        raise SfvError("empty item field")
    if field_type == "item":
        return _parse_item(text)
    if field_type == "list":
        return [_parse_member(part) for part in text.split(",") if part.strip()]
    entries = []
    for part in text.split(","):
        chunk = part.strip()
        if not chunk:
            continue
        if "=" in chunk:
            k, v = chunk.split("=", 1)
            entries.append([k.strip(), _parse_member(v)])
        else:
            sub = chunk.split(";")
            entries.append([
                sub[0].strip(),
                {"kind": "item", "value": {"type": "boolean", "value": True}, "params": _parse_params(sub[1:])},
            ])
    return entries


def serialize_field(field_type, value):
    """Serialize a structured field AST into a header string."""
    if field_type not in VALID_FIELD_TYPES:
        raise SfvError(f"unsupported field_type: {field_type!r}")
    if field_type == "item":
        return _serialize_member(value)
    if field_type == "list":
        return ", ".join(_serialize_member(m) for m in value)
    return ", ".join(f"{k}={_serialize_member(m)}" for k, m in value)


def roundtrip_field(field_type, raw=None, lines=None):
    """Parse, serialize, and re-parse a structured field."""
    ast1 = parse_field(field_type, raw=raw, lines=lines)
    canon1 = serialize_field(field_type, ast1)
    ast2 = parse_field(field_type, raw=canon1)
    canon2 = serialize_field(field_type, ast2)
    return {"canonical": canon1, "idempotent": ast1 == ast2 and canon1 == canon2, "value": ast1}


def evaluate_case(case, default_name="case"):
    """Evaluate a JSON case of structured field operations."""
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict):
            raise SfvError("case must be a JSON object")
        operations = case.get("operations")
        if not isinstance(operations, list):
            raise SfvError("operations must be a list")
        results = []
        for op in operations:
            if not isinstance(op, dict):
                raise SfvError("operation must be an object")
            kind = op.get("op")
            ftype = op.get("field_type")
            if kind == "parse":
                ast = parse_field(ftype, raw=op.get("raw"), lines=op.get("lines"))
                canon = serialize_field(ftype, ast)
                results.append({"op": "parse", "field_type": ftype, "value": ast, "canonical": canon})
            elif kind == "serialize":
                canon = serialize_field(ftype, op.get("value"))
                results.append({"op": "serialize", "field_type": ftype, "canonical": canon})
            elif kind == "roundtrip":
                rt = roundtrip_field(ftype, raw=op.get("raw"), lines=op.get("lines"))
                results.append({"op": "roundtrip", "field_type": ftype, **rt})
            else:
                raise SfvError(f"unsupported op: {kind!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except SfvError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
