"""Route requests against an OpenAPI 3.1 fragment and serialize parameters."""
from urllib.parse import parse_qs, quote

METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")


class CaseError(ValueError):
    pass


def match_route(paths, path):
    parts = path.strip("/").split("/")
    for template, item in paths.items():
        segs = template.strip("/").split("/")
        if len(segs) != len(parts):
            continue
        values = {}
        for seg, part in zip(segs, parts):
            if seg.startswith("{") and seg.endswith("}"):
                values[seg[1:-1]] = part
            elif seg != part:
                break
        else:
            return template, item, values
    return None, None, None


def convert(text, schema):
    kind = schema.get("type", "string")
    if kind == "integer":
        return int(text)
    if kind == "number":
        return float(text)
    if kind == "boolean":
        return text == "true"
    if kind == "array":
        return [convert(x, schema.get("items", {})) for x in text.split(",")]
    return text


def read_param(p, values, query, headers):
    name, schema = p["name"], p.get("schema", {})
    if p["in"] == "path":
        raw = values.get(name)
    elif p["in"] == "query":
        found = query.get(name)
        if found and schema.get("type") == "array":
            return [convert(x, schema.get("items", {})) for x in found]
        raw = found[0] if found else None
    else:
        raw = headers.get(name.lower())
    return None if raw is None else convert(raw, schema)


def pick_media(accept, types):
    if not types:
        return None
    if not accept:
        return types[0]
    for item in accept.split(","):
        wanted = item.split(";")[0].strip()
        if wanted == "*/*":
            return types[0]
        if wanted in types:
            return wanted
    return "NOT_ACCEPTABLE"


def handle(paths, req):
    out = {"id": req["id"], "error": None, "param": None, "template": None, "operation": None,
           "params": None, "response": None, "media_type": None}
    path, _, query = req["path"].partition("?")
    template, item, values = match_route(paths, path)
    if template is None:
        return dict(out, error="NOT_FOUND")
    out["template"] = template
    method = req["method"].lower()
    if method not in item:
        return dict(out, error="METHOD_NOT_ALLOWED")
    op = item[method]
    out["operation"] = op.get("operationId")
    headers = {k.lower(): v for k, v in req.get("headers", {}).items()}
    qs = parse_qs(query)
    params = {}
    for p in op.get("parameters", []):
        label = f"{p['in']}.{p['name']}"
        try:
            value = read_param(p, values, qs, headers)
        except ValueError:
            return dict(out, error="PARAM_INVALID", param=label)
        if value is None:
            if p.get("required"):
                return dict(out, error="PARAM_MISSING", param=label)
            continue
        params[label] = value
    code = "200" if "200" in op.get("responses", {}) else "default"
    content = op.get("responses", {}).get(code, {}).get("content", {})
    media = pick_media(headers.get("accept"), list(content))
    if media == "NOT_ACCEPTABLE":
        return dict(out, error=media)
    return dict(out, params=params, response=code if code in op.get("responses", {}) else None, media_type=media)


def serialize(item):
    name, loc, value = item["name"], item["in"], item["value"]
    style = item.get("style") or ("form" if loc == "query" else "simple")
    explode = item.get("explode", style == "form")
    if style not in ("simple", "form"):
        return {"id": item["id"], "error": "STYLE_INVALID", "result": None}
    if isinstance(value, bool):
        value = str(value).lower()
    if isinstance(value, list):
        values = [quote(str(v), safe="") for v in value]
        if style == "form":
            text = "&".join(f"{name}={v}" for v in values) if explode else f"{name}=" + ",".join(values)
        else:
            text = ",".join(values)
    elif isinstance(value, dict):
        pairs = [f"{k}={quote(str(v), safe='')}" for k, v in value.items()]
        text = ",".join(pairs) if style == "simple" else "&".join(pairs)
    else:
        text = quote(str(value), safe="")
        text = f"{name}={text}" if style == "form" else text
    return {"id": item["id"], "error": None, "result": text}


def evaluate_case(payload):
    if not isinstance(payload, dict) or not payload.get("name"):
        raise CaseError("name required")
    paths = payload.get("paths")
    if not isinstance(paths, dict) or not paths:
        raise CaseError("paths must be a non-empty object")
    requests = payload.get("requests")
    if not isinstance(requests, list):
        raise CaseError("requests must be an array")
    return {"name": payload["name"], "valid": True, "error": None,
            "requests": [handle(paths, r) for r in requests],
            "serialized": [serialize(s) for s in payload.get("serialize", [])]}
