"""Minimal GraphQL lexer and parser prototype."""
import re

_TOK_RE = re.compile(r'\s+|(\.\.\.|[{}():=$@\[\]!])|("[^"\n]*")|(-?\d+)|([_A-Za-z][_0-9A-Za-z]*)')


class GraphQLSyntaxError(ValueError):
    """Raised when a GraphQL document cannot be parsed."""


def tokenize(document):
    if not isinstance(document, str):
        raise GraphQLSyntaxError("document must be a string")
    out, pos, n = [], 0, len(document)
    while pos < n:
        m = _TOK_RE.match(document, pos)
        if not m:
            raise GraphQLSyntaxError(f"unexpected character at {pos}")
        pos = m.end()
        if m.group(1):
            out.append({"kind": "PUNCT", "value": m.group(1)})
        elif m.group(2):
            out.append({"kind": "STRING", "value": m.group(2)[1:-1]})
        elif m.group(3):
            out.append({"kind": "INT", "value": int(m.group(3))})
        elif m.group(4):
            out.append({"kind": "NAME", "value": m.group(4)})
    out.append({"kind": "EOF", "value": None})
    return out


class _SimpleParser:
    def __init__(self, tokens):
        self.tokens, self.i = tokens, 0

    def cur(self):
        return self.tokens[self.i]

    def eat(self, val=None):
        t = self.cur()
        if val is not None and t["value"] != val:
            raise GraphQLSyntaxError(f"expected {val}, got {t['value']}")
        self.i += 1
        return t

    def parse_doc(self):
        defs = []
        while self.cur()["kind"] != "EOF":
            t = self.cur()
            if t["value"] == "{":
                defs.append({"kind": "OperationDefinition", "operation": "query", "name": None, "variables": [], "directives": [], "selection_set": self.parse_sel()})
            elif t["value"] in ("query", "mutation", "subscription"):
                op = self.eat()["value"]
                name = self.eat()["value"] if self.cur()["kind"] == "NAME" else None
                defs.append({"kind": "OperationDefinition", "operation": op, "name": name, "variables": [], "directives": [], "selection_set": self.parse_sel()})
            elif t["value"] == "fragment":
                self.eat()
                fname = self.eat()["value"]
                self.eat("on")
                defs.append({"kind": "FragmentDefinition", "name": fname, "type_condition": self.eat()["value"], "directives": [], "selection_set": self.parse_sel()})
            else:
                raise GraphQLSyntaxError(f"unexpected token {t['value']}")
        return {"kind": "Document", "definitions": defs}

    def parse_sel(self):
        self.eat("{")
        items = []
        while self.cur()["value"] != "}":
            if self.cur()["kind"] == "EOF":
                raise GraphQLSyntaxError("unclosed selection set")
            if self.cur()["value"] == "...":
                self.eat()
                items.append({"kind": "FragmentSpread", "name": self.eat()["value"], "directives": []})
                continue
            name, args = self.eat()["value"], {}
            if self.cur()["value"] == "(":
                self.eat("(")
                while self.cur()["value"] != ")":
                    ak = self.eat()["value"]
                    self.eat(":")
                    vt = self.eat()
                    args[ak] = {"kind": vt["kind"].lower(), "value": vt["value"]}
                self.eat(")")
            sub = self.parse_sel() if self.cur()["value"] == "{" else None
            items.append({"kind": "Field", "alias": None, "name": name, "arguments": args, "directives": [], "selection_set": sub})
        self.eat("}")
        return items


def parse_document(document):
    return _SimpleParser(tokenize(document)).parse_doc()
