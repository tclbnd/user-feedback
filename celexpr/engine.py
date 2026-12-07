"""Parse and evaluate rule expressions against a set of declared variables."""
import re

TOKEN = re.compile(r"""\s*(?:(?P<num>\d+\.\d+|\d+[uU]?)|(?P<str>"[^"]*"|'[^']*')|(?P<id>[A-Za-z_][A-Za-z0-9_]*)
  |(?P<op>==|!=|<=|>=|&&|\|\||[-+*/%!<>?:.,()\[\]{}]))""", re.X)
LEVELS = [("||",), ("&&",), ("==", "!=", "<", "<=", ">", ">=", "in"), ("+", "-"), ("*", "/", "%")]
OPS = {
    "+": lambda a, b: a + b, "-": lambda a, b: a - b, "*": lambda a, b: a * b, "%": lambda a, b: a % b,
    "/": lambda a, b: a // b if isinstance(a, int) and isinstance(b, int) else a / b,
    "==": lambda a, b: a == b, "!=": lambda a, b: a != b, "<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b, ">=": lambda a, b: a >= b, "in": lambda a, b: a in b,
}
ERRORS = [(ZeroDivisionError, "DIVISION_BY_ZERO"), (KeyError, "NO_SUCH_KEY"), (IndexError, "INDEX_OUT_OF_BOUNDS"),
          (NameError, "UNDECLARED_REFERENCE"), (SyntaxError, "PARSE_ERROR"), (TypeError, "NO_MATCHING_OVERLOAD")]
FUNCS = {"size": len, "int": int, "double": float, "string": str, "dyn": lambda v: v}

class CaseError(ValueError):
    pass

class Parser:
    def __init__(self, text):
        self.toks = [(m.lastgroup, m.group(m.lastgroup)) for m in TOKEN.finditer(text)] + [("eof", "")]
        if sum(len(m.group(0)) for m in TOKEN.finditer(text)) != len(text.rstrip()): raise SyntaxError(text)
        self.i = 0
    def take(self, *vals):
        k, v = self.toks[self.i]
        if k in ("op", "id") and v in vals:
            self.i += 1
            return v
        return None
    def need(self, val):
        if not self.take(val): raise SyntaxError(val)
    def expr(self):
        cond = self.binary(0)
        if not self.take("?"): return cond
        a = self.binary(0)
        self.need(":")
        return ("cond", cond, a, self.expr())
    def binary(self, lvl):
        if lvl == len(LEVELS): return self.unary()
        node = self.binary(lvl + 1)
        while True:
            op = self.take(*LEVELS[lvl])
            if not op: return node
            node = ("bin", op, node, self.binary(lvl + 1))
    def unary(self):
        if self.take("!"): return ("not", self.unary())
        if self.take("-"): return ("neg", self.unary())
        node = self.primary()
        while True:
            if self.take("."):
                name = self.toks[self.i][1]
                self.i += 1
                node = ("call", name, [node] + self.args(")")) if self.take("(") else ("sel", node, name)
            elif self.take("["):
                node = ("idx", node, self.expr())
                self.need("]")
            else: return node
    def args(self, close):
        out = []
        while not self.take(close):
            if out:
                self.need(",")
            out.append(self.expr())
        return out
    def primary(self):
        k, v = self.toks[self.i]
        self.i += 1
        if k == "num": return ("lit", float(v) if "." in v else int(v.rstrip("uU")))
        if k == "str": return ("lit", v[1:-1])
        if k == "id":
            if v in ("true", "false", "null"): return ("lit", {"true": True, "false": False, "null": None}[v])
            return ("call", v, self.args(")")) if self.take("(") else ("var", v)
        if v == "(":
            node = self.expr()
            self.need(")")
            return node
        if v == "[": return ("list", self.args("]"))
        if v == "{":
            pairs = []
            while not self.take("}"):
                if pairs:
                    self.need(",")
                key = self.expr()
                self.need(":")
                pairs.append((key, self.expr()))
            return ("map", pairs)
        raise SyntaxError(v)

def evaluate(node, env):
    k = node[0]
    if k == "lit": return node[1]
    if k == "var":
        if node[1] not in env: raise NameError(node[1])
        return env[node[1]]
    if k == "sel": return evaluate(node[1], env)[node[2]]
    if k == "idx": return evaluate(node[1], env)[evaluate(node[2], env)]
    if k == "list": return [evaluate(x, env) for x in node[1]]
    if k == "map": return {evaluate(a, env): evaluate(b, env) for a, b in node[1]}
    if k == "not": return not evaluate(node[1], env)
    if k == "neg": return -evaluate(node[1], env)
    if k == "cond": return evaluate(node[2] if evaluate(node[1], env) else node[3], env)
    if k == "bin" and node[1] in ("&&", "||"):
        left = evaluate(node[2], env)
        if left == (node[1] == "||"): return left
        return evaluate(node[3], env)
    if k == "bin": return OPS[node[1]](evaluate(node[2], env), evaluate(node[3], env))
    return call(node[1], node[2], env)

def call(name, args, env):
    if name == "has":
        try:
            evaluate(args[0], env)
            return True
        except KeyError: return False
    if name in ("all", "exists", "exists_one", "map", "filter"):
        items, var = evaluate(args[0], env), args[1][1]
        hits = [x for x in items if evaluate(args[2], {**env, var: x})] if name != "map" else items
        if name == "map": return [evaluate(args[2], {**env, var: x}) for x in items]
        return {"all": len(hits) == len(items), "exists": bool(hits), "exists_one": len(hits) == 1, "filter": hits}[name]
    if name not in FUNCS: raise NameError(name)
    return FUNCS[name](*[evaluate(a, env) for a in args])

def kind(value):
    for t, name in ((bool, "bool"), (int, "int"), (float, "double"), (str, "string"), (list, "list"), (dict, "map")):
        if isinstance(value, t): return name
    return "null_type"

def run_expr(text, env):
    row = {"expr": text, "type": None, "result": None, "error": None}
    try:
        parser = Parser(text)
        tree = parser.expr()
        if parser.toks[parser.i][0] != "eof": raise SyntaxError(text)
        value = evaluate(tree, env)
        row["type"], row["result"] = kind(value), {"kind": kind(value), "value": value}
    except Exception as exc:
        row["error"] = next((code for t, code in ERRORS if isinstance(exc, t)), "INVALID_ARGUMENT")
    return row

def evaluate_case(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not payload["name"]:
        raise CaseError("case needs a non-empty name")
    exprs, decls, values = payload.get("exprs"), payload.get("decls", {}), payload.get("vars", {})
    if not isinstance(exprs, list) or not exprs or set(decls) != set(values):
        raise CaseError("exprs must be a non-empty list and vars must match decls")
    return {"name": payload["name"], "valid": True, "error": None, "results": [run_expr(e, values) for e in exprs]}
