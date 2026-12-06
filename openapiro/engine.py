"""Route requests against an OpenAPI 3.1 fragment and serialize parameters.

Implements the OpenAPI 3.1.1 path/parameter rules (sections 4.8.8, 4.8.9 and
the style tables of 4.8.12), RFC 6570 style expansions and RFC 9110 12.5
content negotiation.
"""
import re
from urllib.parse import quote, unquote

METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
LOCATIONS = ("path", "query", "header")
LOCATION_RANK = {"path": 0, "query": 1, "header": 2}
DEFAULT_STYLE = {"path": "simple", "query": "form", "header": "simple"}
LOCATION_STYLES = {
    "path": ("simple", "label", "matrix"),
    "query": ("form", "spaceDelimited", "pipeDelimited", "deepObject"),
    "header": ("simple",),
}
ARRAY_ONLY_STYLES = ("spaceDelimited", "pipeDelimited")
SCALAR_TYPES = ("string", "integer", "number", "boolean")
BASIC_TYPES = SCALAR_TYPES + ("array", "object")
INT_RE = re.compile(r"^[+-]?\d+$")
NUM_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
MEDIA_TOKEN_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
Q_RE = re.compile(r"^(?:0(?:\.\d{1,3})?|1(?:\.0{1,3})?)$")
BRACKET_RE = re.compile(r"^([^\[\]]+)\[([^\[\]]*)\]$")


class CaseError(ValueError):
    """Raised when the OpenAPI description or case payload is malformed."""


# ---------------------------------------------------------------------------
# Description validation
# ---------------------------------------------------------------------------

def _validate_schema(schema):
    if not isinstance(schema, dict):
        raise CaseError("schema must be an object")
    kind = schema.get("type", "string")
    if kind not in BASIC_TYPES:
        raise CaseError("unsupported schema type: %r" % (kind,))
    if kind == "array":
        item_type = schema.get("items", {}).get("type", "string")
        if item_type not in SCALAR_TYPES:
            raise CaseError("array items must use a scalar type")
    if kind == "object":
        for prop in (schema.get("properties") or {}).values():
            if not isinstance(prop, dict) or prop.get("type", "string") not in SCALAR_TYPES:
                raise CaseError("object properties must use scalar types")


def _normalize_param(raw):
    if not isinstance(raw, dict):
        raise CaseError("parameter must be an object")
    name, location = raw.get("name"), raw.get("in")
    if not isinstance(name, str) or not name:
        raise CaseError("parameter name must be a non-empty string")
    if location not in LOCATION_RANK:
        raise CaseError("parameter 'in' must be path, query or header")
    style = raw.get("style", DEFAULT_STYLE[location])
    if style not in LOCATION_STYLES[location]:
        raise CaseError("style %r is not allowed for in=%r" % (style, location))
    explode = raw.get("explode", style == "form")
    if not isinstance(explode, bool):
        raise CaseError("explode must be a boolean")
    schema = raw.get("schema", {})
    _validate_schema(schema)
    ptype = schema.get("type", "string")
    if style in ARRAY_ONLY_STYLES and (ptype != "array" or explode):
        raise CaseError("%s only supports arrays with explode=false" % style)
    if style == "deepObject" and (ptype != "object" or not explode):
        raise CaseError("deepObject only supports objects with explode=true")
    param = dict(raw)
    param["style"], param["explode"], param["schema"] = style, explode, schema
    return param


def _split_template(template):
    if not isinstance(template, str) or not template.startswith("/"):
        raise CaseError("path template must start with /: %r" % template)
    segments = [] if template == "/" else template.strip("/").split("/")
    parsed, variables, shape = [], [], []
    for seg in segments:
        if len(seg) >= 3 and seg.startswith("{") and seg.endswith("}"):
            variable = seg[1:-1]
            if not variable:
                raise CaseError("empty path variable in %r" % template)
            parsed.append(("var", variable))
            variables.append(variable)
            shape.append("{}")
        else:
            parsed.append(("lit", seg))
            shape.append(seg)
    return parsed, variables, tuple(shape)


def build_description(payload):
    if not isinstance(payload, dict):
        raise CaseError("payload must be an object")
    if not isinstance(payload.get("name"), str) or not payload["name"]:
        raise CaseError("name required")
    raw_paths = payload.get("paths")
    if not isinstance(raw_paths, dict) or not raw_paths:
        raise CaseError("paths must be a non-empty object")
    if not isinstance(payload.get("requests"), list):
        raise CaseError("requests must be an array")

    paths, shapes = {}, {}
    for template, item in raw_paths.items():
        if not isinstance(item, dict):
            raise CaseError("path item must be an object: %r" % template)
        parsed, variables, shape = _split_template(template)
        if shape in shapes:
            raise CaseError("same-shape templates differ only by variable names: %r and %r"
                            % (shapes[shape], template))
        shapes[shape] = template
        shared = [_normalize_param(p) for p in item.get("parameters", [])]
        operations = {}
        for method, op in item.items():
            if method not in METHODS:
                continue
            if not isinstance(op, dict):
                raise CaseError("operation must be an object: %s %s" % (method, template))
            merged = {(p["name"], p["in"]): p for p in shared}
            for raw_param in op.get("parameters", []):
                param = _normalize_param(raw_param)
                merged[(param["name"], param["in"])] = param
            required_path = {p["name"] for p in merged.values()
                             if p["in"] == "path" and p.get("required")}
            if required_path != set(variables):
                raise CaseError(
                    "template variables and required path parameters mismatch: %r" % template)
            params = sorted(merged.values(),
                            key=lambda p: (LOCATION_RANK[p["in"]], p["name"]))
            operations[method] = {"raw": op, "params": params}
        paths[template] = {
            "segments": parsed,
            "variables": variables,
            "literal_count": sum(1 for kind, _ in parsed if kind == "lit"),
            "operations": operations,
        }

    request_ids = set()
    for req in payload["requests"]:
        if not isinstance(req, dict):
            raise CaseError("request must be an object")
        rid = req.get("id")
        if rid is None or rid in request_ids:
            raise CaseError("request id must be present and unique")
        request_ids.add(rid)
        if not isinstance(req.get("method"), str) or not req["method"]:
            raise CaseError("request method must be a non-empty string")
        if not isinstance(req.get("path"), str) or not req["path"].startswith("/"):
            raise CaseError("request path must start with /")
        if "headers" in req and not isinstance(req["headers"], dict):
            raise CaseError("request headers must be an object")

    for entry in payload.get("serialize", []):
        if not isinstance(entry, dict):
            raise CaseError("serialize entry must be an object")
        for key in ("id", "name", "in", "value"):
            if key not in entry:
                raise CaseError("serialize entry missing %r" % key)
        if not isinstance(entry["name"], str) or not isinstance(entry["in"], str):
            raise CaseError("serialize name/in must be strings")
        if "style" in entry and not isinstance(entry["style"], str):
            raise CaseError("serialize style must be a string")
        if "explode" in entry and not isinstance(entry["explode"], bool):
            raise CaseError("serialize explode must be a boolean")
    return paths


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------

def match_route(paths, raw_path):
    """Return (status, template, info, captures).

    status is "ok", "not_found" or "ambiguous". Literal segments outrank
    template variables; a tie between distinct templates is ambiguous.
    """
    parts = [""] if raw_path == "/" else raw_path.strip("/").split("/")
    candidates = []
    for template, info in paths.items():
        segments = info["segments"]
        if segments == [] and parts == [""]:
            candidates.append((info["literal_count"], template, info, {}))
            continue
        if len(segments) != len(parts):
            continue
        captures = {}
        for (kind, token), part in zip(segments, parts):
            if kind == "var":
                captures[token] = part
            elif token != part:
                break
        else:
            candidates.append((info["literal_count"], template, info, captures))
    if not candidates:
        return "not_found", None, None, None
    best = max(candidates, key=lambda c: c[0])
    winners = [c for c in candidates if c[0] == best[0]]
    if len(winners) > 1:
        return "ambiguous", None, None, None
    return "ok", best[1], best[2], best[3]


# ---------------------------------------------------------------------------
# Query string handling (percent-decoded, literal '+' preserved)
# ---------------------------------------------------------------------------

def split_query(query):
    values, brackets = {}, {}
    for pair in query.split("&"):
        if not pair:
            continue
        name, sep, value = pair.partition("=")
        if not sep:
            value = ""
        name, value = unquote(name), unquote(value)
        match = BRACKET_RE.match(name)
        if match:
            root, key = match.group(1), match.group(2)
            brackets.setdefault(root, {}).setdefault(key, []).append(value)
        else:
            values.setdefault(name, []).append(value)
    return values, brackets


# ---------------------------------------------------------------------------
# Type coercion
# ---------------------------------------------------------------------------

def _scalar(text, schema):
    kind = schema.get("type", "string")
    if kind == "integer":
        if not isinstance(text, str) or not INT_RE.match(text):
            raise ValueError("not an integer: %r" % text)
        return int(text)
    if kind == "number":
        if not isinstance(text, str) or not NUM_RE.match(text):
            raise ValueError("not a number: %r" % text)
        return float(text)
    if kind == "boolean":
        if text not in ("true", "false"):
            raise ValueError("not a boolean: %r" % text)
        return text == "true"
    if kind != "string":
        raise ValueError("unsupported type: %r" % kind)
    return text


def coerce(raw, schema):
    kind = schema.get("type", "string")
    if kind == "array":
        if not isinstance(raw, list):
            raise ValueError("array value expected")
        return [coerce(item, schema.get("items", {})) for item in raw]
    if kind == "object":
        if not isinstance(raw, dict):
            raise ValueError("object value expected")
        properties = schema.get("properties", {})
        return {key: coerce(value, properties.get(key, {"type": "string"}))
                for key, value in raw.items()}
    if isinstance(raw, (list, dict)):
        raise ValueError("scalar value expected")
    return _scalar(raw, schema)


# ---------------------------------------------------------------------------
# Styled parameter extraction
# ---------------------------------------------------------------------------

def _pairs_from_csv(text, decode):
    tokens = text.split(",")
    if len(tokens) < 2 or len(tokens) % 2:
        raise ValueError("object body must be key,value,key,value")
    return {decode(tokens[i]): decode(tokens[i + 1]) for i in range(0, len(tokens), 2)}


def _object_body(text, explode, pair_sep, decode):
    if not explode:
        return _pairs_from_csv(text, decode)
    result = {}
    for part in text.split(pair_sep):
        key, sep, value = part.partition("=")
        if not sep:
            raise ValueError("exploded object pair expected")
        result[decode(key)] = decode(value)
    return result


def _read_path(param, segment):
    style, explode = param["style"], param["explode"]
    kind = param["schema"].get("type", "string")
    name = param["name"]
    if style == "matrix":
        parts = [part for part in segment.split(";") if part != ""]
        if not parts:
            raise ValueError("matrix prefix missing")
        if kind == "object" and explode:
            return _object_body(";".join(parts), True, ";", unquote)
        first, rest = parts[0], parts[1:]
        key, sep, value = first.partition("=")
        if not sep or key != name or rest:
            raise ValueError("malformed matrix parameter")
        if kind == "object":
            return _pairs_from_csv(value, unquote)
        if kind == "array":
            return [unquote(item) for item in value.split(",")]
        return unquote(value)

    if style == "label":
        if not segment.startswith("."):
            raise ValueError("label prefix missing")
        body = segment[1:]
    else:
        body = segment
    if kind == "object":
        return _object_body(body, explode, "." if style == "label" and explode else ",", unquote)
    if kind == "array":
        raw = body.split(".") if style == "label" and explode else body.split(",")
        return [unquote(item) for item in raw]
    return unquote(body)


def _read_query(param, values, brackets):
    style, explode = param["style"], param["explode"]
    kind = param["schema"].get("type", "string")
    name = param["name"]
    if style == "deepObject":
        nested = brackets.get(name)
        if nested is None:
            return None
        return {key: occurrences[0] for key, occurrences in nested.items()}
    occurrences = values.get(name)
    if style == "form" and kind == "object" and explode:
        properties = param["schema"].get("properties", {})
        result = {key: found[0] for key in properties
                  for found in [values.get(key)] if found}
        return result if result else None
    if occurrences is None:
        return None
    if style == "form":
        if kind == "array":
            return list(occurrences) if explode else occurrences[0].split(",")
        if kind == "object":
            return _pairs_from_csv(occurrences[0], unquote)
        return occurrences[0]
    if style == "spaceDelimited":
        return occurrences[0].split(" ")
    if style == "pipeDelimited":
        return occurrences[0].split("|")
    raise ValueError("unsupported query style: %r" % style)


def _read_header(param, text):
    kind = param["schema"].get("type", "string")
    explode = param["explode"]
    if kind == "object":
        return _object_body(text, explode, ",", lambda x: x)
    if kind == "array":
        return text.split(",")
    return text


def _resolve_param(param, captures, values, brackets, headers):
    location = param["in"]
    if location == "path":
        raw = _read_path(param, captures[param["name"]])
    elif location == "query":
        raw = _read_query(param, values, brackets)
    else:
        text = headers.get(param["name"].lower())
        raw = None if text is None else _read_header(param, text)
    if raw is None:
        return None
    return coerce(raw, param["schema"])


# ---------------------------------------------------------------------------
# Responses and content negotiation (RFC 9110 12.5.1)
# ---------------------------------------------------------------------------

def choose_response(responses):
    numeric = sorted((key for key in responses
                      if isinstance(key, str) and key.isdigit() and 200 <= int(key) <= 299),
                     key=int)
    if numeric:
        return numeric[0]
    if "2XX" in responses:
        return "2XX"
    if "default" in responses:
        return "default"
    return None


def parse_accept(header):
    ranges = []
    for entry in (header or "").split(","):
        pieces = [piece.strip() for piece in entry.split(";")]
        if not pieces or not pieces[0] or "/" not in pieces[0]:
            continue
        main, subtype = pieces[0].split("/", 1)
        if not MEDIA_TOKEN_RE.match(main) or not (subtype == "*" or MEDIA_TOKEN_RE.match(subtype)):
            continue
        quality, valid = 1.0, True
        for piece in pieces[1:]:
            key, sep, val = piece.partition("=")
            if key.strip() == "q":
                if not sep or not Q_RE.match(val.strip()):
                    valid = False
                    break
                quality = float(val.strip())
        if valid:
            ranges.append((main.lower(), subtype.lower(), quality))
    return ranges


def pick_media(accept_header, declared):
    if not declared:
        return None
    ranges = parse_accept(accept_header)
    if not ranges:
        return declared[0]
    chosen = None  # (effective q, declaration index)
    for index, media_type in enumerate(declared):
        main, subtype = media_type.lower().split("/", 1)
        effective = None  # (specificity, q); most specific matching range wins
        for range_main, range_sub, quality in ranges:
            if range_main == "*" and range_sub == "*":
                specificity = 0
            elif range_main == main and range_sub == "*":
                specificity = 1
            elif range_main == main and range_sub == subtype:
                specificity = 2
            else:
                continue
            if effective is None or specificity > effective[0] or (
                    specificity == effective[0] and quality > effective[1]):
                effective = (specificity, quality)
        if effective is None or effective[1] == 0:
            continue
        if chosen is None or effective[1] > chosen[0] or (
                effective[1] == chosen[0] and index < chosen[1]):
            chosen = (effective[1], index)
    return "NOT_ACCEPTABLE" if chosen is None else declared[chosen[1]]


# ---------------------------------------------------------------------------
# Request handling
# ---------------------------------------------------------------------------

def _blank_request(rid):
    return {"id": rid, "error": None, "param": None, "template": None,
            "operation": None, "params": None, "response": None, "media_type": None}


def handle(paths, req):
    out = _blank_request(req["id"])
    raw_path, _, query = req["path"].partition("?")
    status, template, info, captures = match_route(paths, raw_path)
    if status == "not_found":
        return dict(out, error="NOT_FOUND")
    if status == "ambiguous":
        return dict(out, error="AMBIGUOUS_PATH")
    out["template"] = template
    method = req["method"].lower()
    if method not in info["operations"]:
        return dict(out, error="METHOD_NOT_ALLOWED")
    operation = info["operations"][method]
    raw_op = operation["raw"]
    out["operation"] = raw_op.get("operationId") or "%s %s" % (req["method"].upper(), template)

    values, brackets = split_query(query)
    headers = {key.lower(): value for key, value in req.get("headers", {}).items()}
    params = {}
    for param in operation["params"]:
        label = "%s.%s" % (param["in"], param["name"])
        try:
            value = _resolve_param(param, captures, values, brackets, headers)
        except ValueError:
            return dict(out, error="PARAM_INVALID", param=label)
        if value is None:
            if param.get("required"):
                return dict(out, error="PARAM_MISSING", param=label)
            continue
        params[label] = value

    responses = raw_op.get("responses", {})
    code = choose_response(responses)
    content = responses.get(code, {}).get("content", {}) if code else {}
    media = pick_media(headers.get("accept"), list(content))
    if media == "NOT_ACCEPTABLE":
        return dict(out, error="NOT_ACCEPTABLE")
    return dict(out, params=params, response=code, media_type=media)


# ---------------------------------------------------------------------------
# Parameter serialization (OpenAPI 3.1.1 4.8.12 style tables)
# ---------------------------------------------------------------------------

def _is_primitive(value):
    return isinstance(value, bool) or isinstance(value, (str, int, float))


def _serialization_error(entry_id, error):
    return {"id": entry_id, "error": error, "result": None}


def _encode(value):
    if isinstance(value, bool):
        value = "true" if value else "false"
    return quote(str(value), safe="")


def _validate_serialize_value(style, value):
    if value is None:
        return False
    if not _is_primitive(value) and not isinstance(value, (list, dict)):
        return False
    if style in ARRAY_ONLY_STYLES and not isinstance(value, list):
        return False
    if style == "deepObject" and not isinstance(value, dict):
        return False
    if isinstance(value, list):
        return all(_is_primitive(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _is_primitive(item) for k, item in value.items())
    return True


def serialize(entry):
    entry_id, name, location, value = entry["id"], entry["name"], entry["in"], entry["value"]
    if location not in LOCATION_RANK:
        return _serialization_error(entry_id, "STYLE_INVALID")
    style = entry.get("style", DEFAULT_STYLE[location])
    explode = entry.get("explode", style == "form")
    if style not in LOCATION_STYLES[location] or not isinstance(explode, bool):
        return _serialization_error(entry_id, "STYLE_INVALID")
    if style in ARRAY_ONLY_STYLES and explode:
        return _serialization_error(entry_id, "STYLE_INVALID")
    if style == "deepObject" and not explode:
        return _serialization_error(entry_id, "STYLE_INVALID")
    if not _validate_serialize_value(style, value):
        return _serialization_error(entry_id, "VALUE_INVALID")

    if isinstance(value, dict):
        keys = [_encode(str(k)) for k in value]
        vals = [_encode(v) for v in value.values()]
        if style == "simple":
            text = (",".join("%s=%s" % (k, v) for k, v in zip(keys, vals)) if explode
                    else ",".join(x for pair in zip(keys, vals) for x in pair))
        elif style == "label":
            text = ("." + ".".join("%s=%s" % (k, v) for k, v in zip(keys, vals))) if explode \
                else "." + ",".join(x for pair in zip(keys, vals) for x in pair)
        elif style == "matrix":
            text = (";" + ";".join("%s=%s" % (k, v) for k, v in zip(keys, vals))) if explode \
                else ";%s=%s" % (name, ",".join(x for pair in zip(keys, vals) for x in pair))
        elif style == "form":
            text = ("&".join("%s=%s" % (k, v) for k, v in zip(keys, vals))) if explode \
                else "%s=%s" % (name, ",".join(x for pair in zip(keys, vals) for x in pair))
        else:  # deepObject
            text = "&".join("%s[%s]=%s" % (name, k, v) for k, v in zip(keys, vals))
    elif isinstance(value, list):
        vals = [_encode(v) for v in value]
        if style == "simple":
            text = ",".join(vals)
        elif style == "label":
            text = ("." + ".".join(vals)) if explode else "." + ",".join(vals)
        elif style == "matrix":
            if explode:
                text = "".join(";%s=%s" % (name, v) for v in vals)
            else:
                text = ";%s=%s" % (name, ",".join(vals))
        elif style == "form":
            text = ("&".join("%s=%s" % (name, v) for v in vals)) if explode \
                else "%s=%s" % (name, ",".join(vals))
        elif style == "spaceDelimited":
            text = "%s=%s" % (name, "%20".join(vals))
        else:  # pipeDelimited
            text = "%s=%s" % (name, "|".join(vals))
    else:
        encoded = _encode(value)
        if style == "simple":
            text = encoded
        elif style == "label":
            text = "." + encoded
        elif style == "matrix":
            text = ";%s=%s" % (name, encoded)
        else:  # form
            text = "%s=%s" % (name, encoded)
    return {"id": entry_id, "error": None, "result": text}


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def evaluate_case(payload):
    paths = build_description(payload)
    return {
        "name": payload["name"],
        "valid": True,
        "error": None,
        "requests": [handle(paths, req) for req in payload["requests"]],
        "serialized": [serialize(entry) for entry in payload.get("serialize", [])],
    }
