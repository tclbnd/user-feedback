"""Prompt template renderer with a taint-tracking sandbox."""
from __future__ import annotations

import json
import re


class TemplateError(ValueError):
    """Raised on template syntax, sandbox, or schema violation."""


_ESCAPE_MODES = ("xml", "markdown_fence", "none")

_XML_ESCAPES = {
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#x27;",
}


def _escape_xml_text(text):
    return "".join(_XML_ESCAPES.get(ch, ch) for ch in text)


def _markdown_fence(text):
    k = 0
    for m in re.finditer(r"`+", text):
        if len(m.group(0)) > k:
            k = len(m.group(0))
    fence = "`" * max(3, k + 1)
    return fence + "\n" + text + "\n" + fence


def _auto_escape(text, mode):
    if mode == "xml":
        return _escape_xml_text(text)
    if mode == "markdown_fence":
        return _markdown_fence(text)
    return text


class _Undefined(TemplateError):
    """Internal: undefined variable/key (rescuable by ``| default``)."""


class _Undef:
    pass


UNDEF = _Undef()


class _Val:
    """A value carrying taint / escaped-safety flags through evaluation."""

    __slots__ = ("v", "tainted", "safe")

    def __init__(self, v, tainted=False, safe=False):
        self.v = v
        self.tainted = tainted
        self.safe = safe


class _LoopInfo:
    __slots__ = ("index", "index0", "first", "last", "length")

    def __init__(self, i, n):
        self.index = i + 1
        self.index0 = i
        self.first = i == 0
        self.last = i == n - 1
        self.length = n


_LOOP_ATTRS = ("index", "index0", "first", "last", "length")


def _to_str(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return v
    raise TemplateError(f"cannot render value of type {type(v).__name__}")


def _truthy(val):
    return bool(val.v)


# ---------------------------------------------------------------------------
# Template lexer (tags, whitespace control, raw blocks, comments)
# ---------------------------------------------------------------------------

_OPENER_RE = re.compile(r"\{\{-?|\{%-?|\{#-?")
_CLOSE_OUT_RE = re.compile(r"-?\}\}")
_CLOSE_STMT_RE = re.compile(r"-?%\}")
_CLOSE_COMMENT_RE = re.compile(r"-?#\}")
_ENDRAW_RE = re.compile(r"\{%-?\s*endraw\s*-?%\}")


def _lex(template):
    tokens = []  # ("text", s) | ("out", expr_src) | ("stmt", stmt_src)
    pos = 0
    n = len(template)
    strip_next = False
    while pos < n:
        m = _OPENER_RE.search(template, pos)
        if m is None:
            tail = template[pos:]
            if strip_next:
                tail = tail.lstrip()
            if tail:
                tokens.append(("text", tail))
            break
        text = template[pos:m.start()]
        if strip_next:
            text = text.lstrip()
            strip_next = False
        opener = m.group(0)
        if opener.endswith("-"):
            text = text.rstrip()
        if text:
            tokens.append(("text", text))
        kind = opener[:2]
        if kind == "{{":
            close = _CLOSE_OUT_RE.search(template, m.end())
            if close is None:
                raise TemplateError("unclosed interpolation tag")
            tokens.append(("out", template[m.end():close.start()]))
            if close.group(0).startswith("-"):
                strip_next = True
            pos = close.end()
        elif kind == "{%":
            close = _CLOSE_STMT_RE.search(template, m.end())
            if close is None:
                raise TemplateError("unclosed statement tag")
            stmt = template[m.end():close.start()].strip()
            if close.group(0).startswith("-"):
                strip_next = True
            pos = close.end()
            if stmt == "raw":
                endm = _ENDRAW_RE.search(template, pos)
                if endm is None:
                    raise TemplateError("unclosed raw block")
                inner = template[pos:endm.start()]
                if strip_next:
                    inner = inner.lstrip()
                    strip_next = False
                tag = endm.group(0)
                if tag.startswith("{%-"):  # noqa: SIM108 - clarity
                    inner = inner.rstrip()
                if tag.endswith("-%}"):
                    strip_next = True
                if inner:
                    tokens.append(("text", inner))
                pos = endm.end()
            else:
                tokens.append(("stmt", stmt))
        else:  # "{#"
            close = _CLOSE_COMMENT_RE.search(template, m.end())
            if close is None:
                raise TemplateError("unclosed comment tag")
            if close.group(0).startswith("-"):
                strip_next = True
            pos = close.end()
    return tokens


# ---------------------------------------------------------------------------
# Expression lexer / parser
# ---------------------------------------------------------------------------

_EXPR_RE = re.compile(
    r"""\s*(?:
        (?P<str>'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")
      | (?P<num>\d+\.\d+|\.\d+|\d+)
      | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
      | (?P<op>==|!=|<=|>=|[<>()\[\].|,])
    )""",
    re.VERBOSE,
)

_STR_ESCAPES = {"'": "'", '"': '"', "\\": "\\", "n": "\n", "t": "\t"}


def _unescape_string(raw):
    body = raw[1:-1]
    out = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\":
            i += 1
            if i >= len(body) or body[i] not in _STR_ESCAPES:
                raise TemplateError("unsupported escape in string literal")
            out.append(_STR_ESCAPES[body[i]])
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _tokenize_expr(src):
    toks = []
    pos = 0
    while pos < len(src):
        if src[pos].isspace():
            pos += 1
            continue
        m = _EXPR_RE.match(src, pos)
        if m is None:
            raise TemplateError(f"invalid token in expression: {src[pos:pos + 12]!r}")
        pos = m.end()
        if m.lastgroup == "str":
            toks.append(("str", m.group()))
        elif m.lastgroup == "num":
            toks.append(("num", m.group()))
        elif m.lastgroup == "name":
            toks.append(("name", m.group()))
        else:
            toks.append(("op", m.group()))
    return toks


class _ExprParser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else None

    def next(self):
        tok = self.peek()
        self.i += 1
        return tok

    def expect_op(self, op):
        tok = self.next()
        if tok != ("op", op):
            raise TemplateError(f"expected {op!r} in expression")

    def parse_or(self):
        node = self.parse_and()
        while self.peek() == ("name", "or"):
            self.next()
            node = ("or", node, self.parse_and())
        return node

    def parse_and(self):
        node = self.parse_not()
        while self.peek() == ("name", "and"):
            self.next()
            node = ("and", node, self.parse_not())
        return node

    def parse_not(self):
        if self.peek() == ("name", "not"):
            self.next()
            return ("not", self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self):
        node = self.parse_pipe()
        while True:
            tok = self.peek()
            if tok in (("op", "=="), ("op", "!="), ("op", "<"),
                       ("op", "<="), ("op", ">"), ("op", ">=")):
                self.next()
                node = ("cmp", tok[1], node, self.parse_pipe())
            elif tok == ("name", "in"):
                self.next()
                node = ("cmp", "in", node, self.parse_pipe())
            elif tok == ("name", "not") and self.i + 1 < len(self.toks) \
                    and self.toks[self.i + 1] == ("name", "in"):
                self.i += 2
                node = ("cmp", "not in", node, self.parse_pipe())
            else:
                break
        return node

    def parse_pipe(self):
        node = self.parse_postfix()
        while self.peek() == ("op", "|"):
            self.next()
            tok = self.next()
            if tok is None or tok[0] != "name":
                raise TemplateError("expected filter name after '|'")
            arg = None
            if self.peek() == ("op", "("):
                self.next()
                arg = self.parse_or()
                self.expect_op(")")
            node = ("filter", tok[1], arg, node)
        return node

    def parse_postfix(self):
        node = self.parse_primary()
        while True:
            tok = self.peek()
            if tok == ("op", "."):
                self.next()
                name = self.next()
                if name is None or name[0] != "name":
                    raise TemplateError("expected attribute name after '.'")
                node = ("attr", node, name[1])
            elif tok == ("op", "["):
                self.next()
                idx = self.parse_or()
                self.expect_op("]")
                node = ("sub", node, idx)
            else:
                break
        return node

    def parse_primary(self):
        tok = self.next()
        if tok is None:
            raise TemplateError("unexpected end of expression")
        if tok[0] == "str":
            return ("lit", _unescape_string(tok[1]))
        if tok[0] == "num":
            return ("lit", float(tok[1]) if "." in tok[1] else int(tok[1]))
        if tok[0] == "name":
            if tok[1] == "true":
                return ("lit", True)
            if tok[1] == "false":
                return ("lit", False)
            if tok[1] == "null":
                return ("lit", None)
            if tok[1] in ("and", "or", "not", "in"):
                raise TemplateError(f"unexpected keyword: {tok[1]}")
            return ("var", tok[1])
        if tok == ("op", "("):
            node = self.parse_or()
            self.expect_op(")")
            return node
        raise TemplateError(f"unexpected token in expression: {tok[1]!r}")


def _compile_expr(src):
    toks = _tokenize_expr(src)
    if not toks:
        raise TemplateError("empty expression")
    parser = _ExprParser(toks)
    node = parser.parse_or()
    if parser.peek() is not None:
        raise TemplateError(f"unexpected trailing token: {parser.peek()[1]!r}")
    return node


# ---------------------------------------------------------------------------
# Expression evaluation
# ---------------------------------------------------------------------------

def _eq(a, b):
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    return a == b


def _contains(container, item):
    if isinstance(container, str):
        if not isinstance(item, str):
            raise TemplateError("'in' on string requires string operand")
        return item in container
    if isinstance(container, list):
        return any(_eq(item, x) for x in container)
    if isinstance(container, dict):
        return isinstance(item, str) and item in container
    raise TemplateError("'in' requires string, list, or dict operand")


def _compare(op, a, b):
    if op == "==":
        return _eq(a, b)
    if op == "!=":
        return not _eq(a, b)
    if op == "in":
        return _contains(b, a)
    if op == "not in":
        return not _contains(b, a)
    try:
        if op == "<":
            return a < b
        if op == "<=":
            return a <= b
        if op == ">":
            return a > b
        return a >= b
    except TypeError as exc:
        raise TemplateError(f"incomparable operands: {exc}") from exc


_NO_ARG_FILTERS = ("trim", "lower", "upper", "escape_xml", "escape_json", "safe")
_ARG_FILTERS = ("default", "join", "truncate")


def _apply_filter(fname, argnode, val, env, ctx):
    if fname in _NO_ARG_FILTERS:
        if argnode is not None:
            raise TemplateError(f"filter '{fname}' takes no argument")
    elif fname in _ARG_FILTERS:
        if argnode is None:
            raise TemplateError(f"filter '{fname}' requires an argument")
    else:
        raise TemplateError(f"unknown filter: {fname}")
    if val.v is UNDEF and fname != "default":
        raise TemplateError("undefined variable")

    v = val.v
    tainted = val.tainted
    if fname == "trim":
        return _Val(_to_str(v).strip(), tainted)
    if fname == "lower":
        return _Val(_to_str(v).lower(), tainted)
    if fname == "upper":
        return _Val(_to_str(v).upper(), tainted)
    if fname == "default":
        fallback = _eval(argnode, env, ctx)
        if v is UNDEF or v is None or v == "":
            return _Val(fallback.v, fallback.tainted)
        return val
    if fname == "join":
        sep = _eval(argnode, env, ctx)
        if not isinstance(v, list):
            raise TemplateError("join requires a list")
        joined = _to_str(sep.v).join(_to_str(x) for x in v)
        return _Val(joined, tainted or sep.tainted)
    if fname == "truncate":
        n = _eval(argnode, env, ctx).v
        if not isinstance(n, int) or isinstance(n, bool) or n < 0:
            raise TemplateError("truncate requires a non-negative integer")
        s = _to_str(v)
        return _Val(s[:n] + "..." if len(s) > n else s, tainted)
    if fname == "escape_xml":
        return _Val(_escape_xml_text(_to_str(v)), tainted, safe=True)
    if fname == "escape_json":
        return _Val(json.dumps(_to_str(v), ensure_ascii=False), tainted, safe=True)
    # safe
    return _Val(v, tainted=False, safe=True)


def _eval(node, env, ctx):
    kind = node[0]
    if kind == "lit":
        return _Val(node[1])
    if kind == "var":
        name = node[1]
        if name.startswith("_"):
            raise TemplateError(f"private variable access: {name}")
        if name in env:
            return env[name]
        raise _Undefined(f"undefined variable: {name}")
    if kind == "attr":
        base = _eval(node[1], env, ctx)
        attr = node[2]
        if attr.startswith("_"):
            raise TemplateError(f"private attribute access: {attr}")
        v = base.v
        if isinstance(v, dict):
            if attr in v:
                return _Val(v[attr], tainted=base.tainted)
            raise _Undefined(f"undefined key: {attr}")
        if isinstance(v, _LoopInfo):
            if attr in _LOOP_ATTRS:
                return _Val(getattr(v, attr))
            raise TemplateError(f"unknown loop attribute: {attr}")
        raise TemplateError(f"cannot access attribute '{attr}' on {type(v).__name__}")
    if kind == "sub":
        base = _eval(node[1], env, ctx)
        key = _eval(node[2], env, ctx).v
        if isinstance(key, str) and key.startswith("_"):
            raise TemplateError(f"private key access: {key}")
        v = base.v
        if isinstance(v, dict):
            if not isinstance(key, str):
                raise TemplateError("dict subscript requires a string key")
            if key in v:
                return _Val(v[key], tainted=base.tainted)
            raise _Undefined(f"undefined key: {key}")
        if isinstance(v, list):
            if not isinstance(key, int) or isinstance(key, bool):
                raise TemplateError("list subscript requires an integer")
            if -len(v) <= key < len(v):
                return _Val(v[key], tainted=base.tainted)
            raise _Undefined(f"list index out of range: {key}")
        raise TemplateError(f"cannot subscript {type(v).__name__}")
    if kind == "filter":
        fname, argnode, inner = node[1], node[2], node[3]
        try:
            val = _eval(inner, env, ctx)
        except _Undefined:
            if fname == "default" and inner[0] in ("var", "attr", "sub"):
                val = _Val(UNDEF)
            else:
                raise
        return _apply_filter(fname, argnode, val, env, ctx)
    if kind == "or":
        left = _eval(node[1], env, ctx)
        return left if _truthy(left) else _eval(node[2], env, ctx)
    if kind == "and":
        left = _eval(node[1], env, ctx)
        return _eval(node[2], env, ctx) if _truthy(left) else left
    if kind == "not":
        return _Val(not _truthy(_eval(node[1], env, ctx)))
    if kind == "cmp":
        a = _eval(node[2], env, ctx)
        b = _eval(node[3], env, ctx)
        return _Val(_compare(node[1], a.v, b.v))
    raise TemplateError(f"unknown expression node: {kind}")


# ---------------------------------------------------------------------------
# Template parser / renderer
# ---------------------------------------------------------------------------

def _parse(tokens):
    nodes, pos, term = _parse_block(tokens, 0, ())
    if term is not None:
        raise TemplateError(f"unexpected tag: {term!r}")
    return nodes


def _parse_block(tokens, pos, end_heads):
    nodes = []
    while pos < len(tokens):
        kind, val = tokens[pos]
        if kind == "text":
            nodes.append(("text", val))
            pos += 1
        elif kind == "out":
            nodes.append(("out", _compile_expr(val)))
            pos += 1
        else:
            head = val.split(None, 1)[0] if val else ""
            if head in end_heads:
                return nodes, pos, val
            if head == "if":
                node, pos = _parse_if(tokens, pos)
                nodes.append(node)
            elif head == "for":
                node, pos = _parse_for(tokens, pos)
                nodes.append(node)
            else:
                raise TemplateError(f"unknown statement: {val!r}")
    return nodes, pos, None


def _parse_if(tokens, pos):
    cond_src = tokens[pos][1][2:].strip()
    if not cond_src:
        raise TemplateError("if requires a condition")
    branches = []
    else_body = None
    while True:
        cond = _compile_expr(cond_src)
        body, pos, term = _parse_block(tokens, pos + 1, ("elif", "else", "endif"))
        branches.append((cond, body))
        if term is None:
            raise TemplateError("if without endif")
        head = term.split(None, 1)[0]
        if head == "elif":
            cond_src = term[4:].strip()
            if not cond_src:
                raise TemplateError("elif requires a condition")
            continue
        if head == "else":
            if term.strip() != "else":
                raise TemplateError("else takes no arguments")
            else_body, pos, term = _parse_block(tokens, pos + 1, ("endif",))
            if term is None:
                raise TemplateError("if without endif")
        return ("if", branches, else_body), pos + 1


_FOR_RE = re.compile(r"^for\s+([A-Za-z][A-Za-z0-9_]*)\s+in\s+(.+)$", re.S)


def _parse_for(tokens, pos):
    stmt = tokens[pos][1]
    m = _FOR_RE.match(stmt)
    if m is None:
        raise TemplateError(f"malformed for statement: {stmt!r}")
    varname = m.group(1)
    seq = _compile_expr(m.group(2))
    body, pos, term = _parse_block(tokens, pos + 1, ("else", "endfor"))
    if term is None:
        raise TemplateError("for without endfor")
    else_body = None
    if term.split(None, 1)[0] == "else":
        if term.strip() != "else":
            raise TemplateError("else takes no arguments")
        else_body, pos, term = _parse_block(tokens, pos + 1, ("endfor",))
        if term is None:
            raise TemplateError("for without endfor")
    return ("for", varname, seq, body, else_body), pos + 1


class _RenderCtx:
    __slots__ = ("escape_mode", "max_iterations", "steps")

    def __init__(self, escape_mode, max_iterations):
        self.escape_mode = escape_mode
        self.max_iterations = max_iterations
        self.steps = 0


def _render_nodes(nodes, env, ctx, out):
    for node in nodes:
        kind = node[0]
        if kind == "text":
            out.append(node[1])
        elif kind == "out":
            val = _eval(node[1], env, ctx)
            if val.v is UNDEF:
                raise TemplateError("undefined variable")
            s = _to_str(val.v)
            if val.tainted and not val.safe:
                s = _auto_escape(s, ctx.escape_mode)
            out.append(s)
        elif kind == "if":
            for cond, body in node[1]:
                if _truthy(_eval(cond, env, ctx)):
                    _render_nodes(body, env, ctx, out)
                    break
            else:
                if node[2] is not None:
                    _render_nodes(node[2], env, ctx, out)
        else:  # for
            _, varname, seq_node, body, else_body = node
            seq = _eval(seq_node, env, ctx)
            if not isinstance(seq.v, list):
                raise TemplateError("for requires a list to iterate")
            items = seq.v
            if not items:
                if else_body is not None:
                    _render_nodes(else_body, env, ctx, out)
                continue
            n = len(items)
            for i, item in enumerate(items):
                ctx.steps += 1
                if ctx.steps > ctx.max_iterations:
                    raise TemplateError("iteration limit exceeded")
                child = dict(env)
                child[varname] = _Val(item, tainted=seq.tainted)
                child["loop"] = _Val(_LoopInfo(i, n))
                _render_nodes(body, child, ctx, out)


def render_template(template, context, untrusted_vars=None, escape_mode="xml",
                    max_iterations=200):
    if not isinstance(template, str):
        raise TemplateError("template must be a string")
    if not isinstance(context, dict):
        raise TemplateError("context must be a dict")
    if escape_mode not in _ESCAPE_MODES:
        raise TemplateError(f"invalid escape_mode: {escape_mode!r}")
    if not isinstance(max_iterations, int) or isinstance(max_iterations, bool) \
            or max_iterations <= 0:
        raise TemplateError("max_iterations must be a positive integer")
    if untrusted_vars is None:
        untrusted_vars = []
    if not isinstance(untrusted_vars, (list, tuple)) \
            or not all(isinstance(x, str) for x in untrusted_vars):
        raise TemplateError("untrusted_vars must be a list of strings")
    untrusted = set(untrusted_vars)
    env = {k: _Val(v, tainted=k in untrusted) for k, v in context.items()}
    nodes = _parse(_lex(template))
    ctx = _RenderCtx(escape_mode, max_iterations)
    out = []
    _render_nodes(nodes, env, ctx, out)
    return "".join(out)


def evaluate_case(payload):
    if not isinstance(payload, dict):
        raise TemplateError("case payload must be an object")
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise TemplateError("invalid case name")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise TemplateError("operations must be non-empty list")
    results = []
    for item in ops:
        if not isinstance(item, dict) or item.get("op") != "render":
            raise TemplateError("unsupported op")
        if not isinstance(item.get("template"), str):
            raise TemplateError("render op requires a string template")
        if not isinstance(item.get("context"), dict):
            raise TemplateError("render op requires a dict context")
        out = render_template(
            item["template"],
            item["context"],
            item.get("untrusted_vars"),
            item.get("escape_mode", "xml"),
            item.get("max_iterations", 200),
        )
        results.append({"op": "render", "output": out})
    return {"name": name, "valid": True, "results": results, "error": None}
