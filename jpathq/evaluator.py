"""RFC 9535 JSONPath evaluator.

Consumes the AST produced by :mod:`jpathq.parser` and implements:

* ordered segment/selector evaluation (unions left-to-right, descendants in
  strict pre-order depth-first order);
* RFC 9535 slice clamping (including ``step == 0`` and negative steps);
* three-valued filter logic with ``Nothing`` semantics, strict bool/number
  typing and the built-in function table;
* the section 2.7 Normalized Path formatter.
"""
import re

from .parser import JSONPathError, parse_jsonpath

__all__ = [
    "NOTHING", "JSONPathError", "compile_jsonpath", "evaluate_case",
    "format_normalized_path", "query_jsonpath",
]

# Sentinel for the RFC 9535 "Nothing" value (a query that selects no node).
NOTHING = object()


# ---------------------------------------------------------------------------
# Normalized Path (RFC 9535 section 2.7)
# ---------------------------------------------------------------------------

_NORMAL_ESCAPES = {
    "\\": "\\\\",
    "'": "\\'",
    "\b": "\\b",
    "\f": "\\f",
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
}


def _escape_member(name):
    out = []
    for ch in name:
        if ch in _NORMAL_ESCAPES:
            out.append(_NORMAL_ESCAPES[ch])
        elif ord(ch) <= 0x1F:
            out.append("\\u%04x" % ord(ch))
        else:
            # Double quote, slash and non-ASCII characters stay unescaped.
            out.append(ch)
    return "".join(out)


def format_normalized_path(segments):
    """Format a path tuple of int indexes and str member names."""
    out = ["$"]
    for seg in segments:
        if type(seg) is int:
            out.append("[" + str(seg) + "]")
        else:
            out.append("['" + _escape_member(seg) + "']")
    return "".join(out)


# ---------------------------------------------------------------------------
# Slice (RFC 9535 section 2.3.4.2)
# ---------------------------------------------------------------------------

def _slice_indexes(length, start, end, step):
    """Return the array indexes selected by a slice, in output order."""
    if step is None:
        step = 1
    if step == 0:
        return []
    if step > 0:
        n_start = 0 if start is None else start
        n_end = length if end is None else end
        n_start = min(length, max(-length, n_start))
        n_end = min(length, max(-length, n_end))
        if n_start < 0:
            n_start += length
        if n_end < 0:
            n_end += length
        i = n_start
        while i < n_end:
            yield i
            i += step
    else:
        n_start = length - 1 if start is None else start
        n_end = -length - 1 if end is None else end
        # Normalize then clamp, keeping the bounds in the negative index
        # space so the default end (-n-1) is never clamped away.
        if n_start < 0:
            n_start = max(n_start, -length - 1)
        else:
            n_start = min(n_start, length - 1) - length
        if n_end < 0:
            n_end = max(n_end, -length - 1)
        else:
            n_end = min(n_end, length - 1) - length
        i = n_start
        while i > n_end:
            yield i + length
            i += step


# ---------------------------------------------------------------------------
# Query evaluation
# ---------------------------------------------------------------------------

def query_jsonpath(document, expr):
    """Compile and evaluate *expr* against *document*."""
    ast = parse_jsonpath(expr)
    nodes = [(document, ())]
    for kind, selectors in ast:
        nxt = []
        if kind == "child":
            for value, path in nodes:
                _apply_selectors(value, path, selectors, nxt, document)
        else:  # descendant
            for value, path in nodes:
                _apply_descendant(value, path, selectors, nxt, document)
        nodes = nxt
    return [{"path": format_normalized_path(path), "value": value} for value, path in nodes]


def _apply_descendant(value, path, selectors, out, document):
    # Pre-order DFS: the node itself first, then array elements / object
    # members (objects keep JSON insertion order).
    _apply_selectors(value, path, selectors, out, document)
    if isinstance(value, list):
        for i, child in enumerate(value):
            _apply_descendant(child, path + (i,), selectors, out, document)
    elif isinstance(value, dict):
        for key, child in value.items():
            _apply_descendant(child, path + (key,), selectors, out, document)


def _apply_selectors(value, path, selectors, out, document):
    for selector in selectors:
        kind = selector[0]
        if kind == "name":
            if isinstance(value, dict) and selector[1] in value:
                key = selector[1]
                out.append((value[key], path + (key,)))
        elif kind == "wildcard":
            if isinstance(value, dict):
                out.extend((child, path + (key,)) for key, child in value.items())
            elif isinstance(value, list):
                out.extend((child, path + (i,)) for i, child in enumerate(value))
        elif kind == "index":
            if isinstance(value, list):
                idx = selector[1]
                if idx < 0:
                    idx += len(value)
                if 0 <= idx < len(value):
                    out.append((value[idx], path + (idx,)))
        elif kind == "slice":
            if isinstance(value, list):
                for i in _slice_indexes(len(value), selector[1], selector[2], selector[3]):
                    # _slice_indexes already yields non-negative normalized indexes.
                    out.append((value[i], path + (i,)))
        elif kind == "filter":
            if isinstance(value, (list, dict)):
                members = enumerate(value) if isinstance(value, list) else value.items()
                for key, child in members:
                    if _filter_truth(child, selector[1], document, path):
                        out.append((child, path + (key,)))
        else:  # pragma: no cover - parser guarantees no other tags
            raise JSONPathError("unknown selector " + kind)


# ---------------------------------------------------------------------------
# Filter evaluation (RFC 9535 sections 2.3.5, 2.4)
# ---------------------------------------------------------------------------

def _filter_truth(current, node, root, root_path):
    return _eval_expr(node, current, root, root_path) is True


def _eval_query(node, current, root, _root_path):
    _tag, query_root, _singular, segments = node
    # '$' always refers to the original query document; '@' to the
    # current node being filtered.
    doc = root if query_root == "$" else current
    base_path = ()
    nodes = [(doc, base_path)]
    for kind, selectors in segments:
        nxt = []
        if kind == "child":
            for value, path in nodes:
                _apply_selectors(value, path, selectors, nxt, root)
        else:
            for value, path in nodes:
                _apply_descendant(value, path, selectors, nxt, root)
        nodes = nxt
    return nodes


def _singular_value(node, current, root, root_path):
    nodes = _eval_query(node, current, root, root_path)
    if not nodes:
        return NOTHING
    return nodes[0][0]


def _eval_expr(node, current, root, root_path):
    tag = node[0]
    if tag == "literal":
        return node[1]
    if tag == "query":
        # Bare filter-query: existence test, true iff at least one node.
        return bool(_eval_query(node, current, root, root_path))
    if tag == "not":
        return _not3(_eval_expr(node[1], current, root, root_path))
    if tag == "and":
        return _and3(_eval_expr(node[1], current, root, root_path),
                     _eval_expr(node[2], current, root, root_path))
    if tag == "or":
        return _or3(_eval_expr(node[1], current, root, root_path),
                    _eval_expr(node[2], current, root, root_path))
    if tag == "cmp":
        return _eval_comparison(node, current, root, root_path)
    if tag == "call":
        return _eval_call(node, current, root, root_path)
    raise JSONPathError("unknown filter expression " + tag)  # pragma: no cover


def _not3(value):
    if value is True:
        return False
    if value is False:
        return True
    return None  # Nothing


def _and3(left, right):
    if left is False or right is False:
        return False
    if left is True and right is True:
        return True
    return None


def _or3(left, right):
    if left is True or right is True:
        return True
    if left is False and right is False:
        return False
    return None


def _eval_comparison(node, current, root, root_path):
    _tag, op, left_node, right_node = node
    left = _comparable_value(left_node, current, root, root_path)
    right = _comparable_value(right_node, current, root, root_path)
    if op == "==":
        return _json_equal(left, right)
    if op == "!=":
        return not _json_equal(left, right)
    if op == "<":
        return _json_less(left, right)
    if op == ">":
        return _json_less(right, left)
    if op == "<=":
        return _json_less(left, right) or _json_equal(left, right)
    # ">="
    return _json_less(right, left) or _json_equal(left, right)


def _comparable_value(node, current, root, root_path):
    if node[0] == "literal":
        return node[1]
    if node[0] == "query":
        return _singular_value(node, current, root, root_path)
    return _eval_call(node, current, root, root_path)


def _json_equal(left, right):
    if left is NOTHING or right is NOTHING:
        return left is right
    # bool must never compare equal to a number.
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _json_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict):
        if left.keys() != right.keys():
            return False
        return all(_json_equal(left[k], right[k]) for k in left)
    return left == right


def _json_less(left, right):
    if left is NOTHING or right is NOTHING:
        return False
    if isinstance(left, bool) or isinstance(right, bool):
        return False
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left < right
    if isinstance(left, str) and isinstance(right, str):
        return left < right
    return False


# ---------------------------------------------------------------------------
# Built-in functions (RFC 9535 section 2.4.5)
# ---------------------------------------------------------------------------

# Characters that may legally follow a backslash in an I-Regexp (RFC 9485).
# Outside a character class only the meta-characters are allowed; the two
# extra entries ("-", "]") become valid once inside "[...]".
_IREGEX_ESCAPES = set(". * + ? ( ) [ ] { } | ^ $ \\ / - ]".split(" "))


def _iregex_to_python(pattern, anchored):
    """Adapt an I-Regexp to Python ``re`` semantics.

    Validates the limited I-Regexp escape set, rewrites ``.`` so it excludes
    LF/CR, and (for ``match``) anchors the whole string.  Raises
    ``re.error`` for patterns that are not valid I-Regexp even when Python's
    more permissive engine would accept them.
    """
    out = ["(?:"]
    i = 0
    in_class = False
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\":
            if i + 1 >= len(pattern) or pattern[i + 1] not in _IREGEX_ESCAPES:
                raise re.error("invalid I-Regexp escape")
            out.append(pattern[i:i + 2])
            i += 2
            continue
        if ch == "[":
            in_class = True
            j = i + 1
            if j < len(pattern) and pattern[j] == "^":
                j += 1
            # A literal ] right after the opening bracket is a member.
            if j < len(pattern) and pattern[j] == "]":
                j += 1
            while j < len(pattern):
                if pattern[j] == "\\":
                    if j + 1 >= len(pattern) or pattern[j + 1] not in _IREGEX_ESCAPES:
                        raise re.error("invalid I-Regexp escape")
                    # Escaped characters (incl. \] and \\) stay verbatim;
                    # Python treats them as literals inside a class.
                    j += 2
                    # An escaped ] consumes the backslash pair, so the next
                    # char is the real class terminator.
                elif pattern[j] == "]":
                    break
                else:
                    j += 1
            if j >= len(pattern):
                raise re.error("unterminated character class")
            out.append(pattern[i:j + 1])
            in_class = False
            i = j + 1
            continue
        if ch == ".":
            out.append("[^\n\r]")
        else:
            out.append(ch)
        i += 1
    if in_class:
        raise re.error("unterminated character class")
    out.append(")")
    if anchored:
        out.append("\\Z")
    return "".join(out)


def _iregex_match(pattern, value, full):
    if not isinstance(pattern, str) or not isinstance(value, str):
        return False
    try:
        compiled = re.compile(_iregex_to_python(pattern, full))
    except re.error:
        return False
    if full:
        return compiled.match(value) is not None
    return compiled.search(value) is not None


def _eval_call(node, current, root, root_path):
    _tag, name, args = node
    if name == "length":
        return _builtin_length(_comparable_value(args[0], current, root, root_path))
    if name == "count":
        return len(_eval_query(args[0], current, root, root_path))
    if name == "value":
        nodes = _eval_query(args[0], current, root, root_path)
        return nodes[0][0] if len(nodes) == 1 else NOTHING
    if name == "match":
        value = _comparable_value(args[0], current, root, root_path)
        pattern = _comparable_value(args[1], current, root, root_path)
        return _iregex_match(pattern, value, full=True)
    if name == "search":
        value = _comparable_value(args[0], current, root, root_path)
        pattern = _comparable_value(args[1], current, root, root_path)
        return _iregex_match(pattern, value, full=False)
    raise JSONPathError("unknown function " + repr(name))  # pragma: no cover


def _builtin_length(value):
    if isinstance(value, str):
        return len(value)
    if isinstance(value, (list, dict)):
        return len(value)
    # numbers, bool, null and Nothing have no length.
    return NOTHING


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def compile_jsonpath(expr):
    """Validate syntax and function type signatures."""
    try:
        parse_jsonpath(expr)
        return {"query": expr, "valid_query": True}
    except JSONPathError:
        return {"query": expr, "valid_query": False}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise JSONPathError("case must be an object with an operations list")
        has_doc = "document" in case
        default_doc = case.get("document")
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict):
                raise JSONPathError("operation must be an object")
            kind = op.get("op")
            if kind == "query":
                if "document" not in op and not has_doc:
                    raise JSONPathError("query operation requires document")
                document = op["document"] if "document" in op else default_doc
                matches = query_jsonpath(document, op.get("query"))
                results.append({
                    "op": "query",
                    "query": op["query"],
                    "count": len(matches),
                    "matches": matches,
                })
            elif kind == "compile":
                results.append({"op": "compile", **compile_jsonpath(op.get("query"))})
            else:
                raise JSONPathError("unsupported op: " + repr(kind))
        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}

