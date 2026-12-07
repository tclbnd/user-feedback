"""First cut of the EDN reader: scalars and the four collection kinds."""
import re

TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|#\{|[()\[\]{}]|[^\s()\[\]{}"]+')
OPEN = {"(": ("list", ")"), "[": ("vector", "]"), "{": ("map", "}"), "#{": ("set", "}")}
ESC = {"t": "\t", "n": "\n", "r": "\r", "\\": "\\", '"': '"'}
WORDS = {"nil": ("nil", None), "true": ("boolean", True), "false": ("boolean", False)}


class EDNError(Exception):
    def as_dict(self):
        return {"code": self.args[0], "line": 1, "col": 1}


def _atom(tok):
    if tok in WORDS:
        return dict(zip(("type", "value"), WORDS[tok]))
    if tok.startswith('"'):
        return {"type": "string", "value": re.sub(r"\\(.)", lambda m: ESC.get(m.group(1), m.group(1)), tok[1:-1])}
    if tok.startswith(":"):
        return {"type": "keyword", "value": tok[1:]}
    if re.fullmatch(r"[+-]?\d+", tok):
        return {"type": "integer", "value": int(tok)}
    if re.fullmatch(r"[+-]?\d*\.?\d+(?:[eE][+-]?\d+)?", tok):
        return {"type": "float", "value": float(tok)}
    return {"type": "symbol", "value": tok}


def read_all(text):
    tokens, out, pos = TOKEN.findall(text), [], 0

    def read(pos):
        tok = tokens[pos]
        if tok in ")]}":
            raise EDNError("UNMATCHED_DELIM")
        if tok not in OPEN:
            return _atom(tok), pos + 1
        (kind, close), items, pos = OPEN[tok], [], pos + 1
        while pos < len(tokens) and tokens[pos] != close:
            item, pos = read(pos)
            items.append(item)
        if pos >= len(tokens):
            raise EDNError("UNEXPECTED_EOF")
        if kind == "map":
            items = [list(pair) for pair in zip(items[0::2], items[1::2])]
        return {"type": kind, "value": items}, pos + 1
    while pos < len(tokens):
        node, pos = read(pos)
        out.append(node)
    return out


def evaluate(doc):
    out = []
    for d in doc["documents"]:
        try:
            out.append({"id": d["id"], "values": read_all(d["edn"])})
        except EDNError as exc:
            out.append({"id": d["id"], "error": exc.as_dict()})
    failed = sum("error" in r for r in out)
    return {"documents": out, "ok": len(out) - failed, "failed": failed}
