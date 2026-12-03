"""Template renderer, schema validation and untrusted-slot guardrails."""
import hashlib
import json
import math
import re

from .parser import MISSING, TemplateError, _path_root, analyze_dependencies, parse_template

SCHEMA_TYPES = ("string", "integer", "number", "boolean", "array", "object", "any")
DELIMITER_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,31}")
SCHEMA_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
ROLES = ("system", "user", "assistant")
CONTROL_TOKEN_RE = re.compile(r"<\|[^<>|]{1,32}\|>")
ROLE_HEADER_RE = re.compile(r"(?im)^([ \t]*)(system|assistant|user)(\s*:)")
def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _type_ok(value, t):
    """Type predicate implementing the strict schema rules."""
    if value is None:
        return t == "any"
    if t == "any":
        return True
    if t == "boolean":
        return isinstance(value, bool)
    if t == "integer":
        # Any ``float`` (even integral, e.g. 2.0) is rejected for integer;
        # ``bool`` is an ``int`` subclass and must not pass either.
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "number":
        return _is_number(value) and math.isfinite(value)
    if t == "string":
        return isinstance(value, str)
    if t == "array":
        return isinstance(value, list)
    if t == "object":
        return isinstance(value, dict)
    return True


def validate_variables(schema, variables, strict_vars=False):
    """Apply defaults, enforce required/type contract, return resolved values."""
    resolved = dict(variables)

    # 1. Strict mode rejects every provided variable not declared in the schema.
    if strict_vars:
        undeclared = sorted(k for k in variables if k not in schema)
        if undeclared:
            return None, "UNDECLARED_VARIABLE", "undeclared variables: " + ", ".join(undeclared)

    # 2. Defaults, then required presence (None is absent unless nullable).
    for k, spec in schema.items():
        if k not in resolved and "default" in spec:
            resolved[k] = spec["default"]
    problems = []
    for k in sorted(schema):
        spec = schema[k]
        if not spec.get("required"):
            continue
        if k not in resolved:
            problems.append(k)
        elif resolved[k] is None and not spec.get("nullable", False):
            problems.append(k)
    if problems:
        return None, "MISSING_REQUIRED", "missing required: " + ", ".join(problems)

    # 3. Strict type checking (bool never passes as an integer/number).
    for k, spec in schema.items():
        if k not in resolved:
            continue
        value = resolved[k]
        if value is None and spec.get("nullable", False):
            continue
        t = spec.get("type", "any")
        if not _type_ok(value, t):
            return None, "TYPE_MISMATCH", "variable " + repr(k) + " must be of type " + t
    return resolved, None, None


def _tag_patterns(delimiter):
    # Escape the delimiter so odd-but-permitted names cannot alter the regex.
    d = re.escape(delimiter)
    open_re = re.compile(r"(?i)<\s*(/?)\s*(?:" + d + r")(?=\s|/?>)([^>]*)>")
    return open_re


def sanitize_untrusted(text, delimiter="user_input"):
    """Escape role-escape vectors inside an untrusted value and wrap it.

    Returns ``(wrapped_text, escape_count)``.  Escaping happens in a fixed
    order, and every individual replacement is counted.
    """
    text = str(text)
    count = 0

    # Pass 1: special control tokens such as <|im_start|>.
    def _token(m):
        nonlocal count
        count += 1
        token = m.group(0)
        return "&lt;" + token[1:-1] + "&gt;"

    text = CONTROL_TOKEN_RE.sub(_token, text)

    # Pass 2: forged opening/closing delimiter tags.
    def _tag(m):
        nonlocal count
        count += 1
        return "&lt;" + m.group(0)[1:-1] + "&gt;"

    text = _tag_patterns(delimiter).sub(_tag, text)

    # Pass 3: role headers at the start of a line ("system:", "user:", ...).
    def _header(m):
        nonlocal count
        count += 1
        return m.group(1) + "[" + m.group(2) + "]" + m.group(3)

    text = ROLE_HEADER_RE.sub(_header, text)

    return "<" + delimiter + ">" + text + "</" + delimiter + ">", count


def _lookup(path, variables, loops):
    """Resolve a dot path against loop scopes then top-level variables."""
    if path == "this" or path.startswith("this."):
        if not loops:
            return MISSING
        cur = loops[-1]["item"]
        rest = path[5:] if path.startswith("this.") else ""
        segs = rest.split(".") if rest else []
    elif path.startswith("@"):
        if not loops:
            return MISSING
        frame = loops[-1]
        if path == "@index":
            return frame["index"]
        if path == "@first":
            return frame["first"]
        return frame["last"]
    else:
        segs = path.split(".")
        if segs[0] not in variables:
            return MISSING
        cur = variables[segs[0]]
        segs = segs[1:]
    for seg in segs:
        if isinstance(cur, dict) and seg in cur:
            cur = cur[seg]
        else:
            return MISSING
    return cur


def _stringify(value):
    if value is MISSING or value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return str(value)


def _json_filter(value):
    if value is MISSING:
        return "null"
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _truthy(value):
    if value is MISSING or value is None or value is False:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value == 0:
        return False
    if value == "" or value == [] or value == {}:
        return False
    return True


def _apply_filter(name, arg, value):
    if name == "default":
        if value is MISSING or value is None or value == "":
            return arg
        return value
    if name == "trim":
        return _stringify(value).strip()
    if name == "upper":
        return _stringify(value).upper()
    if name == "lower":
        return _stringify(value).lower()
    if name == "json":
        return _json_filter(value)
    if name == "truncate":
        s = _stringify(value)
        if len(s) <= arg:
            return s
        if arg > 3:
            return s[: arg - 3] + "..."
        return s[:arg]
    raise TemplateError("unknown filter: " + repr(name), "UNKNOWN_FILTER")


def _apply_filters(filters, value):
    for flt in filters:
        value = _apply_filter(flt["name"], flt.get("arg"), value)
    return value


class _RenderContext:
    """Per-render state: variables, escaping counter, schema."""

    def __init__(self, schema, variables):
        self.schema = schema
        self.variables = variables
        self.escape_count = 0

    def untrusted_delimiter(self, root):
        spec = self.schema.get(root) if root is not None else None
        if spec is None:
            return None
        if not spec.get("untrusted", False):
            return None
        return spec.get("delimiter", "user_input")

    def interpolate(self, node, loops):
        path = node["path"]
        value = _lookup(path, self.variables, loops)
        # Filters act on the raw value, before escaping/wrapping.
        value = _apply_filters(node["filters"], value)
        text = _stringify(value)
        delimiter = self.untrusted_delimiter(_path_root(path, [m["root"] for m in loops]))
        if delimiter is not None:
            text, escapes = sanitize_untrusted(text, delimiter)
            self.escape_count += escapes
        return text


def _render_nodes(nodes, ctx, loops):
    out = []
    for node in nodes:
        kind = node["type"]
        if kind == "raw":
            out.append(node["value"])
        elif kind == "var":
            out.append(ctx.interpolate(node, loops))
        elif kind == "if":
            cond = _lookup(node["cond"], ctx.variables, loops)
            branch = node["then"] if _truthy(cond) else (node["else"] or [])
            out.append(_render_nodes(branch, ctx, loops))
        elif kind == "each":
            coll = _lookup(node["path"], ctx.variables, loops)
            if coll is MISSING or coll is None:
                continue
            if not isinstance(coll, list):
                raise TemplateError("value for 'each' is not iterable", "NOT_ITERABLE")
            root = _path_root(node["path"], [m["root"] for m in loops])
            n = len(coll)
            for idx, item in enumerate(coll):
                frame = {"root": root, "item": item, "index": idx,
                         "first": idx == 0, "last": idx == n - 1}
                out.append(_render_nodes(node["body"], ctx, loops + [frame]))
    return "".join(out)


def _render_text(nodes, ctx):
    return _render_nodes(nodes, ctx, [])


def _build_audit(schema, deps, provided):
    decl, ref = sorted(schema), deps["all_vars"]
    miss = sorted(k for k in decl if schema[k].get("required") and k not in provided and "default" not in schema[k])
    return {
        "declared_vars": decl, "referenced_vars": ref, "missing_required": miss,
        "undeclared_referenced": sorted(v for v in ref if v not in schema),
        "undeclared_provided": sorted(v for v in provided if v not in schema),
        "unused_declared": sorted(v for v in decl if v not in ref),
        "untrusted_vars": sorted(v for v, r in deps["by_var"].items() if r["untrusted"] and r["interpolated"]),
        "escape_count": 0,
    }


def _structural(message):
    return TemplateError(message, "SYNTAX_ERROR")


def _validate_default(key, spec):
    t = spec.get("type", "any")
    value = spec["default"]
    if value is None:
        if t != "any" and not spec.get("nullable", False):
            raise _structural("default for " + repr(key) + " does not satisfy nullable/type")
        return
    if not _type_ok(value, t):
        raise _structural("default for " + repr(key) + " does not satisfy type " + t)


def _validate_schema(schema):
    if not isinstance(schema, dict):
        raise _structural("schema must be an object")
    for key, spec in schema.items():
        if not isinstance(key, str) or not SCHEMA_KEY_RE.fullmatch(key):
            raise _structural("invalid schema variable name: " + repr(key))
        if not isinstance(spec, dict):
            raise _structural("schema spec for " + repr(key) + " must be an object")
        t = spec.get("type", "any")
        if t not in SCHEMA_TYPES:
            raise _structural("invalid type for " + repr(key) + ": " + repr(t))
        for flag in ("required", "nullable", "untrusted"):
            if flag in spec and not isinstance(spec[flag], bool):
                raise _structural(flag + " for " + repr(key) + " must be a boolean")
        if "delimiter" in spec:
            d = spec["delimiter"]
            if not isinstance(d, str) or not DELIMITER_RE.fullmatch(d):
                raise _structural("invalid delimiter for " + repr(key))
        if "default" in spec:
            _validate_default(key, spec)
    return schema


def _validate_template(template):
    if not isinstance(template, dict):
        raise _structural("template must be an object")
    messages = template.get("messages")
    if not isinstance(messages, list) or not messages:
        raise _structural("template requires a non-empty messages list")
    for msg in messages:
        if not isinstance(msg, dict):
            raise _structural("message must be an object")
        if msg.get("role") not in ROLES:
            raise _structural("invalid role: " + repr(msg.get("role")))
        if not isinstance(msg.get("content"), str):
            raise _structural("message content must be a string")
    if "strict_vars" in template and not isinstance(template["strict_vars"], bool):
        raise _structural("strict_vars must be a boolean")
    template["schema"] = _validate_schema(template.get("schema", {}))
    return template


def _validate_variables_input(variables):
    if variables is None:
        return {}
    if not isinstance(variables, dict):
        raise _structural("variables must be an object")
    for key in variables:
        if not isinstance(key, str):
            raise _structural("variable names must be strings")
    return variables


def _parse_messages(template):
    return [{"role": m["role"], "ast": parse_template(m["content"])} for m in template["messages"]]


def _empty_deps():
    return {"all_vars": [], "by_role": [], "by_var": {}}


def _failed_result(code, message, deps, audit):
    return {"ok": False, "error_code": code, "error": message, "messages": [],
            "dependencies": deps, "audit": audit, "fingerprint": None}


def inspect_template(template, variables=None):
    schema = template.get("schema", {})
    variables = variables or {}
    try:
        parsed = _parse_messages(template)
    except TemplateError as exc:
        # Template syntax problems are reported on the operation result; the
        # case itself remains structurally valid.
        return {"ok": False, "error_code": exc.code, "error": str(exc),
                "dependencies": _empty_deps(), "audit": _build_audit(schema, _empty_deps(), variables)}
    deps = analyze_dependencies(parsed, schema)
    return {"ok": True, "error_code": None, "error": None, "dependencies": deps,
            "audit": _build_audit(schema, deps, variables)}


def render_messages(template, variables):
    schema = template.get("schema", {})
    try:
        parsed = _parse_messages(template)
    except TemplateError as exc:
        return _failed_result(exc.code, str(exc), _empty_deps(), _build_audit(schema, _empty_deps(), variables))
    deps = analyze_dependencies(parsed, schema)
    audit = _build_audit(schema, deps, variables)
    resolved, err_code, err_msg = validate_variables(schema, variables, template.get("strict_vars", False))
    if err_code:
        return _failed_result(err_code, err_msg, deps, audit)
    ctx = _RenderContext(schema, resolved)
    try:
        rendered = [{"role": m["role"], "content": _render_text(m["ast"], ctx)} for m in parsed]
    except TemplateError as exc:
        # Runtime failures (UNKNOWN_FILTER, NOT_ITERABLE, ...) are reported on
        # the operation result rather than invalidating the whole case.
        audit["escape_count"] = ctx.escape_count
        return _failed_result(exc.code, str(exc), deps, audit)
    audit["escape_count"] = ctx.escape_count
    fp = hashlib.sha256(json.dumps({"messages": rendered}, ensure_ascii=False, sort_keys=True,
                                   separators=(",", ":")).encode("utf-8")).hexdigest()
    return {"ok": True, "error_code": None, "error": None, "messages": rendered,
            "dependencies": deps, "audit": audit, "fingerprint": fp}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict):
            raise _structural("case must be an object")
        operations = case.get("operations")
        if not isinstance(operations, list) or not operations:
            raise _structural("case requires non-empty operations")
        prepared = []
        for op in operations:
            if not isinstance(op, dict):
                raise _structural("operation must be an object")
            kind = op.get("op")
            if kind not in ("render", "inspect"):
                raise _structural("unsupported op: " + repr(kind))
            prepared.append((kind, _validate_template(op.get("template")),
                             _validate_variables_input(op.get("variables"))))
        results = []
        for kind, template, variables in prepared:
            if kind == "render":
                out = render_messages(template, variables)
            else:
                out = inspect_template(template, variables)
            results.append({"op": kind, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except TemplateError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
