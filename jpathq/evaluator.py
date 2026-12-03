"""Basic JSONPath evaluator prototype."""
import re
from .parser import JSONPathError, parse_jsonpath

NOTHING = object()
_CMP_RE = re.compile(r"^@\.([A-Za-z_]\w*)\s*(==|!=|<|<=|>|>=)\s*(.+)$")


def format_normalized_path(segments):
    return "$" + "".join(f"[{s}]" if isinstance(s, int) else f"['{s}']" for s in segments)


def _parse_lit(raw):
    s = raw.strip()
    if (s.startswith("'") and s.endswith("'")) or (s.startswith('"') and s.endswith('"')):
        return s[1:-1]
    if s in ("true", "false", "null"):
        return {"true": True, "false": False, "null": None}[s]
    return float(s) if "." in s else int(s)


def _eval_filter(item, expr):
    m = _CMP_RE.match(expr)
    if not m or not isinstance(item, dict) or m.group(1) not in item:
        return False
    left, op, right = item[m.group(1)], m.group(2), _parse_lit(m.group(3))
    if op == "==":
        return left == right
    if op == "!=":
        return left != right
    try:
        return {"<": left < right, "<=": left <= right, ">": left > right, ">=": left >= right}[op]
    except TypeError:
        return False


def _descend(val, path, name, out):
    if isinstance(val, dict):
        for k, v in val.items():
            if k == name:
                out.append((v, path + (k,)))
            _descend(v, path + (k,), name, out)
    elif isinstance(val, list):
        for i, v in enumerate(val):
            _descend(v, path + (i,), name, out)


def query_jsonpath(document, expr):
    nodes = [(document, ())]
    for seg in parse_jsonpath(expr):
        nxt, kind = [], seg[0]
        for val, path in nodes:
            if kind == "name" and isinstance(val, dict) and seg[1] in val:
                nxt.append((val[seg[1]], path + (seg[1],)))
            elif kind == "wild":
                if isinstance(val, dict):
                    nxt.extend((v, path + (k,)) for k, v in val.items())
                elif isinstance(val, list):
                    nxt.extend((v, path + (i,)) for i, v in enumerate(val))
            elif kind == "index" and isinstance(val, list):
                idx = seg[1] if seg[1] >= 0 else len(val) + seg[1]
                if 0 <= idx < len(val):
                    nxt.append((val[idx], path + (idx,)))
            elif kind == "slice" and isinstance(val, list):
                nxt.extend((val[i], path + (i,)) for i in range(*slice(seg[1], seg[2], seg[3]).indices(len(val))))
            elif kind == "desc_name":
                _descend(val, path, seg[1], nxt)
            elif kind == "filter":
                items = enumerate(val) if isinstance(val, list) else (val.items() if isinstance(val, dict) else ())
                nxt.extend((v, path + (k,)) for k, v in items if _eval_filter(v, seg[1]))
        nodes = nxt
    return [{"path": format_normalized_path(p), "value": v} for v, p in nodes]


def compile_jsonpath(expr):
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
        has_doc, default_doc, results = "document" in case, case.get("document"), []
        for op in case["operations"]:
            k = op.get("op")
            if k == "query":
                if "document" not in op and not has_doc:
                    raise JSONPathError("query operation requires document")
                matches = query_jsonpath(op["document"] if "document" in op else default_doc, op.get("query"))
                results.append({"op": "query", "query": op["query"], "count": len(matches), "matches": matches})
            elif k == "compile":
                results.append({"op": "compile", **compile_jsonpath(op.get("query"))})
            else:
                raise JSONPathError(f"unsupported op: {k!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
