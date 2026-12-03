"""Template tokenizer, AST parser and dependency collector.

The parser builds a small tree of raw text / interpolation / conditional /
loop nodes.  Control blocks are matched with an explicit stack so arbitrarily
nested constructs work and every malformed construct is reported (instead of
silently being treated as text).
"""
import re

# ``this`` / ``this.field`` / loop metadata / ordinary dot paths.
PATH_RE = re.compile(
    r"(?:this(?:\.[A-Za-z_][A-Za-z0-9_]*)*"
    r"|@(?:index|first|last)"
    r"|[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)"
)
FILTER_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
INT_RE = re.compile(r"[0-9]+")

NO_ARG_FILTERS = frozenset({"trim", "upper", "lower", "json"})


class TemplateError(ValueError):
    """Raised on invalid template inputs or render failures."""

    def __init__(self, message, code="SYNTAX_ERROR"):
        super().__init__(message)
        self.code = code


class _Missing:
    """Sentinel distinct from JSON ``null`` (``None``)."""

    __slots__ = ()

    def __repr__(self):  # pragma: no cover - debugging helper
        return "MISSING"

    def __bool__(self):
        return False


MISSING = _Missing()


def _syntax(message):
    return TemplateError(message, "SYNTAX_ERROR")


def _tag_end(content, start):
    """Return the index of the ``}}`` closing a tag opened at ``start``.

    Quotes are honoured so filter arguments such as ``default("}}")`` remain
    usable.  ``{{`` outside a string literal inside a tag is invalid nesting.
    """
    i = start + 2
    n = len(content)
    in_quote = False
    while i < n:
        ch = content[i]
        if in_quote:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_quote = False
            i += 1
            continue
        if ch == '"':
            in_quote = True
            i += 1
            continue
        if content.startswith("}}", i):
            return i
        if content.startswith("{{", i):
            raise _syntax("nested '{{' inside tag")
        i += 1
    raise _syntax("unclosed tag: missing '}}'")


def _tokenize(content):
    tokens = []
    i = 0
    n = len(content)
    while i < n:
        j = content.find("{{", i)
        if j < 0:
            raw = content[i:]
            if "}}" in raw:
                raise _syntax("stray '}}' outside tag")
            if raw:
                tokens.append(("raw", raw))
            break
        raw = content[i:j]
        if "}}" in raw:
            raise _syntax("stray '}}' outside tag")
        if raw:
            tokens.append(("raw", raw))
        end = _tag_end(content, j)
        inner = content[j + 2:end].strip()
        if not inner:
            raise _syntax("empty tag")
        tokens.append(("tag", inner))
        i = end + 2
    return tokens


def _validate_path(expr, what="expression"):
    if not PATH_RE.fullmatch(expr):
        raise _syntax("invalid " + what + ": " + repr(expr))
    return expr


def _split_pipes(expr):
    """Split an expression on ``|`` outside double quoted strings."""
    parts = []
    start = 0
    i = 0
    in_quote = False
    while i < len(expr):
        ch = expr[i]
        if in_quote:
            if ch == "\\":
                if i + 1 >= len(expr):
                    raise _syntax("dangling escape in filter argument")
                nxt = expr[i + 1]
                if nxt not in ('"', "\\"):
                    raise _syntax("invalid escape \\" + nxt + " in filter argument")
                i += 2
                continue
            if ch == '"':
                in_quote = False
            i += 1
            continue
        if ch == '"':
            in_quote = True
        elif ch == "|":
            parts.append(expr[start:i])
            start = i + 1
        i += 1
    if in_quote:
        raise _syntax("unterminated string in filter argument")
    parts.append(expr[start:])
    return parts


def _decode_quoted(text):
    if len(text) < 2 or text[0] != '"' or text[-1] != '"':
        return None
    out = []
    i = 1
    limit = len(text) - 1
    while i < limit:
        ch = text[i]
        if ch == "\\":
            if i + 1 >= limit:
                return None
            nxt = text[i + 1]
            if nxt not in ('"', "\\"):
                return None
            out.append(nxt)
            i += 2
            continue
        if ch == '"':
            return None
        out.append(ch)
        i += 1
    return "".join(out)


def _parse_filter(segment):
    segment = segment.strip()
    if not segment:
        raise _syntax("empty filter in pipeline")
    m = FILTER_NAME_RE.match(segment)
    if not m:
        raise _syntax("bad filter syntax: " + repr(segment))
    name = m.group(0)
    rest = segment[m.end():].strip()
    if name in NO_ARG_FILTERS:
        if rest:
            raise _syntax("filter " + repr(name) + " takes no arguments")
        return {"name": name}
    if name == "default":
        if not (rest.startswith("(") and rest.endswith(")")):
            raise _syntax("default filter requires one quoted argument")
        arg = _decode_quoted(rest[1:-1].strip())
        if arg is None:
            raise _syntax("default filter requires one quoted string argument")
        return {"name": name, "arg": arg}
    if name == "truncate":
        if not (rest.startswith("(") and rest.endswith(")")):
            raise _syntax("truncate filter requires one non-negative integer")
        raw = rest[1:-1].strip()
        if not INT_RE.fullmatch(raw):
            raise _syntax("truncate filter requires one non-negative integer")
        return {"name": name, "arg": int(raw)}
    # Unknown filters are a runtime error, but obviously malformed argument
    # lists are still syntax errors.
    if rest and not (rest.startswith("(") and rest.endswith(")")):
        raise _syntax("bad argument list for filter " + repr(name))
    return {"name": name}


def _parse_expression(tag):
    parts = _split_pipes(tag)
    path = _validate_path(parts[0].strip())
    filters = [_parse_filter(p) for p in parts[1:]]
    return {"type": "var", "path": path, "filters": filters}


def _parse_control_path(tag, keyword):
    rest = tag[len(keyword):]
    if not rest or not rest[0].isspace():
        raise _syntax("invalid control tag: " + repr(tag))
    return _validate_path(rest.strip(), "path for " + keyword)


def parse_template(content):
    """Parse a template string into a list of AST nodes.

    Raises :class:`TemplateError` with code ``SYNTAX_ERROR`` for malformed
    tags and ``UNCLOSED_BLOCK`` for unmatched block structure.
    """
    if not isinstance(content, str):
        raise _syntax("template content must be a string")

    root = []
    stack = [{"kind": "root", "list": root}]
    for kind, value in _tokenize(content):
        frame = stack[-1]
        if kind == "raw":
            frame["list"].append({"type": "raw", "value": value})
            continue

        if value.startswith("#if"):
            path = _parse_control_path(value, "#if")
            node = {"type": "if", "cond": path, "then": [], "else": None}
            frame["list"].append(node)
            stack.append({"kind": "if", "node": node, "list": node["then"]})
            continue
        if value.startswith("#each"):
            path = _parse_control_path(value, "#each")
            node = {"type": "each", "path": path, "body": []}
            frame["list"].append(node)
            stack.append({"kind": "each", "node": node, "list": node["body"]})
            continue
        if value.startswith("#"):
            raise _syntax("unknown block tag: " + repr(value))

        if value.startswith("/"):
            close = value[1:].strip()
            if close not in ("if", "each"):
                raise TemplateError("stray closing tag: " + repr(value), "UNCLOSED_BLOCK")
            top = stack[-1]
            if top["kind"] != close:
                raise TemplateError("mismatched closing tag: " + repr(value), "UNCLOSED_BLOCK")
            stack.pop()
            continue

        if value == "else":
            top = stack[-1]
            if top["kind"] != "if" or top["node"]["else"] is not None:
                raise TemplateError("misplaced or duplicate '{{else}}'", "UNCLOSED_BLOCK")
            top["node"]["else"] = []
            top["list"] = top["node"]["else"]
            continue
        if value.startswith("else"):
            # e.g. "else x" - malformed control tag.
            raise _syntax("invalid control tag: " + repr(value))

        frame["list"].append(_parse_expression(value))

    if len(stack) != 1:
        top = stack[-1]
        raise TemplateError("unclosed '#" + top["kind"] + "' block", "UNCLOSED_BLOCK")
    return root


def _path_root(path, loops):
    """Top-level variable a path depends on, or ``None`` for loop meta."""
    if path == "this" or path.startswith("this."):
        return loops[-1] if loops else None
    if path.startswith("@"):
        return None
    return path.split(".", 1)[0]


def _record(info, root, role, schema, *, condition=False, loop=False, interpolated=False):
    rec = info.get(root)
    if rec is None:
        rec = {
            "roles": set(),
            "used_in_conditions": False,
            "used_in_loops": False,
            "interpolated": False,
            "untrusted": bool((schema.get(root) or {}).get("untrusted", False)),
        }
        info[root] = rec
    rec["roles"].add(role)
    if condition:
        rec["used_in_conditions"] = True
    if loop:
        rec["used_in_loops"] = True
    if interpolated:
        rec["interpolated"] = True


def _walk(nodes, loops, role, schema, info, seen):
    for node in nodes:
        kind = node["type"]
        if kind == "raw":
            continue
        if kind == "var":
            root = _path_root(node["path"], loops)
            if root is not None:
                seen.add(root)
                _record(info, root, role, schema, interpolated=True)
        elif kind == "if":
            root = _path_root(node["cond"], loops)
            if root is not None:
                seen.add(root)
                _record(info, root, role, schema, condition=True)
            _walk(node["then"], loops, role, schema, info, seen)
            if node["else"]:
                _walk(node["else"], loops, role, schema, info, seen)
        elif kind == "each":
            root = _path_root(node["path"], loops)
            if root is not None:
                seen.add(root)
                _record(info, root, role, schema, loop=True)
            _walk(node["body"], loops + ([root] if root is not None else [None]), role, schema, info, seen)


def analyze_dependencies(parsed_messages, schema=None):
    """Collect variable dependencies across parsed messages."""
    schema = schema or {}
    all_vars = set()
    by_role = []
    info = {}
    for idx, msg in enumerate(parsed_messages):
        role = msg["role"]
        seen = set()
        _walk(msg["ast"], [], role, schema, info, seen)
        all_vars |= seen
        by_role.append({"index": idx, "role": role, "vars": sorted(seen)})
    by_var = {}
    for name in sorted(info):
        rec = info[name]
        by_var[name] = {
            "roles": sorted(rec["roles"]),
            "used_in_conditions": rec["used_in_conditions"],
            "used_in_loops": rec["used_in_loops"],
            "interpolated": rec["interpolated"],
            "untrusted": rec["untrusted"],
        }
    return {"all_vars": sorted(all_vars), "by_role": by_role, "by_var": by_var}
