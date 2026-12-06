"""XPath 1.0 evaluator over a JSON-described document tree.

Implements the W3C XPath 1.0 recommendation (location paths, axes,
predicates, operators and the core function library) using only the
standard library.  Nodes keep their identity and every node-set is a
de-duplicated list in stable document order.

https://www.w3.org/TR/1999/REC-xpath-19991116/
"""
import math
import operator
import re

XML_NS = "http://www.w3.org/XML/1998/namespace"
WS = " \t\r\n"
CONTENT_KINDS = frozenset(("root", "element", "text", "comment", "pi"))
AXES = frozenset((
    "child", "descendant", "parent", "ancestor", "following-sibling",
    "preceding-sibling", "following", "preceding", "attribute",
    "namespace", "self", "descendant-or-self", "ancestor-or-self",
))
NODE_TYPES = frozenset(("node", "text", "comment", "processing-instruction"))


class XPathError(Exception):
    """A per-expression failure carrying one of the agreed error codes."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------- nodes

class Node(object):
    __slots__ = ("kind", "tag", "prefix", "ns_uri", "value", "target",
                 "ns_prefix", "parent", "children", "attributes",
                 "ns_nodes", "path", "order", "subtree_end")


class Document(object):
    __slots__ = ("root", "expr_ns", "id_map", "content")


def _require_text(value):
    if not isinstance(value, str):
        raise ValueError("INVALID_FIXTURE")
    return value


def _merge_children(raw_children):
    """Drop empty text and merge adjacent text, per the data model."""
    if raw_children is None:
        return []
    if not isinstance(raw_children, list):
        raise ValueError("INVALID_FIXTURE")
    merged = []
    for child in raw_children:
        if not isinstance(child, dict):
            raise ValueError("INVALID_FIXTURE")
        if child.get("type") == "text":
            value = _require_text(child.get("value"))
            if value == "":
                continue
            if merged and merged[-1].get("type") == "text":
                merged[-1]["value"] += value
            else:
                merged.append({"type": "text", "value": value})
        else:
            merged.append(child)
    return merged


def build_document(tree, expr_ns):
    if not isinstance(tree, dict) or tree.get("type") != "root":
        raise ValueError("INVALID_FIXTURE")
    doc = Document()
    doc.expr_ns = expr_ns
    doc.id_map = {}
    nodes = []
    content = []

    def make(kind, parent, path):
        node = Node()
        node.kind = kind
        node.tag = node.prefix = node.ns_uri = None
        node.value = node.target = node.ns_prefix = None
        node.parent = parent
        node.children = []
        node.attributes = []
        node.ns_nodes = []
        node.path = path
        node.order = len(nodes)
        node.subtree_end = node.order
        nodes.append(node)
        if kind in CONTENT_KINDS:
            content.append(node)
        return node

    def fill(node, raw, ns_scope):
        scope = ns_scope
        if node.kind == "element":
            node.tag = raw.get("tag")
            if not isinstance(node.tag, str):
                raise ValueError("INVALID_FIXTURE")
            prefix = raw.get("prefix")
            node.prefix = prefix if isinstance(prefix, str) and prefix else None
            uri = raw.get("namespace_uri")
            node.ns_uri = uri if isinstance(uri, str) and uri else None
            scope = dict(ns_scope)
            local = raw.get("namespaces")
            if local is not None:
                if not isinstance(local, dict):
                    raise ValueError("INVALID_FIXTURE")
                for pfx, uri2 in local.items():
                    if not isinstance(pfx, str) or not isinstance(uri2, str):
                        raise ValueError("INVALID_FIXTURE")
                    if uri2:
                        scope[pfx] = uri2
                    else:
                        scope.pop(pfx, None)
            scope.setdefault("xml", XML_NS)
            for pfx, uri2 in scope.items():
                ns = make("namespace", node, "%s/#%s" % (node.path, pfx))
                ns.ns_prefix = pfx
                ns.value = uri2
                node.ns_nodes.append(ns)
            attributes = raw.get("attributes")
            if attributes is None:
                attributes = []
            if not isinstance(attributes, list):
                raise ValueError("INVALID_FIXTURE")
            for index, attr in enumerate(attributes):
                if not isinstance(attr, dict):
                    raise ValueError("INVALID_FIXTURE")
                an = make("attribute", node, "%s/@%d" % (node.path, index))
                an.tag = _require_text(attr.get("name"))
                ap = attr.get("prefix")
                an.prefix = ap if isinstance(ap, str) and ap else None
                au = attr.get("namespace_uri")
                an.ns_uri = au if isinstance(au, str) and au else None
                an.value = _require_text(attr.get("value"))
                if attr.get("is_id"):
                    doc.id_map.setdefault(an.value, []).append(node)
                node.attributes.append(an)
        for index, child in enumerate(_merge_children(raw.get("children"))):
            kind = child.get("type")
            path = "/%d" % index if node.path == "/" else "%s/%d" % (node.path, index)
            if kind == "element":
                cn = make("element", node, path)
                node.children.append(cn)
                fill(cn, child, scope)
            elif kind == "text":
                cn = make("text", node, path)
                cn.value = _require_text(child.get("value"))
                node.children.append(cn)
            elif kind == "comment":
                cn = make("comment", node, path)
                cn.value = _require_text(child.get("value"))
                node.children.append(cn)
            elif kind == "processing-instruction":
                cn = make("pi", node, path)
                cn.value = _require_text(child.get("value"))
                cn.target = _require_text(child.get("target"))
                node.children.append(cn)
            else:
                raise ValueError("INVALID_FIXTURE")
        node.subtree_end = len(nodes) - 1

    root = make("root", None, "/")
    fill(root, tree, {})
    doc.root = root
    doc.content = content
    return doc


# ---------------------------------------------------------------- lexer

_NUMBER_RE = re.compile(r"\d+(?:\.\d*)?|\.\d+")


def lex(source):
    tokens = []
    i, n = 0, len(source)
    while i < n:
        c = source[i]
        if c in WS:
            i += 1
            continue
        if c == '"' or c == "'":
            j = source.find(c, i + 1)
            if j < 0:
                raise XPathError("SYNTAX_ERROR")
            tokens.append(("str", source[i + 1:j]))
            i = j + 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and source[i + 1].isdigit()):
            m = _NUMBER_RE.match(source, i)
            tokens.append(("num", float(m.group())))
            i = m.end()
            continue
        if c == ".":
            if source.startswith("..", i):
                tokens.append(("sym", ".."))
                i += 2
            else:
                tokens.append(("sym", "."))
                i += 1
            continue
        if c == "/":
            if source.startswith("//", i):
                tokens.append(("sym", "//"))
                i += 2
            else:
                tokens.append(("sym", "/"))
                i += 1
            continue
        if c == ":":
            if source.startswith("::", i):
                tokens.append(("sym", "::"))
                i += 2
            else:
                tokens.append(("sym", ":"))
                i += 1
            continue
        if c == "!":
            if source.startswith("!=", i):
                tokens.append(("sym", "!="))
                i += 2
                continue
            raise XPathError("SYNTAX_ERROR")
        if c == "<":
            if source.startswith("<=", i):
                tokens.append(("sym", "<="))
                i += 2
            else:
                tokens.append(("sym", "<"))
                i += 1
            continue
        if c == ">":
            if source.startswith(">=", i):
                tokens.append(("sym", ">="))
                i += 2
            else:
                tokens.append(("sym", ">"))
                i += 1
            continue
        if c in "()[]@,+$=-*|":
            tokens.append(("sym", c))
            i += 1
            continue
        if c.isalpha() or c == "_":
            j = i + 1
            while j < n and (source[j].isalnum() or source[j] in "._-"):
                j += 1
            tokens.append(("name", source[i:j]))
            i = j
            continue
        raise XPathError("SYNTAX_ERROR")
    return tokens


# ---------------------------------------------------------------- parser
# AST tuples:
#   ("literal", s) ("number", f) ("variable", (prefix, local))
#   ("call", (prefix, local), [args]) ("binary", op, l, r) ("neg", e)
#   ("union", l, r) ("path", absolute, steps) ("pathexpr", base, steps)
#   ("filter", base, preds)
# step = (axis, nodetest, preds)
# nodetest = ("star",) | ("pstar", prefix) | ("name", prefix, local)
#          | ("type", name) | ("pi", target|None)

_DOS_STEP = ("descendant-or-self", ("type", "node"), ())


class Parser(object):
    def __init__(self, tokens):
        self.toks = tokens
        self.i = 0

    def peek(self, k=0):
        j = self.i + k
        return self.toks[j] if j < len(self.toks) else (None, None)

    def advance(self):
        tok = self.toks[self.i]
        self.i += 1
        return tok

    def expect(self, sym):
        if self.advance() != ("sym", sym):
            raise XPathError("SYNTAX_ERROR")

    def parse(self):
        expr = self.parse_expr()
        if self.i != len(self.toks):
            raise XPathError("SYNTAX_ERROR")
        return expr

    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        node = self.parse_and()
        while self.peek() == ("name", "or"):
            self.advance()
            node = ("binary", "or", node, self.parse_and())
        return node

    def parse_and(self):
        node = self.parse_equality()
        while self.peek() == ("name", "and"):
            self.advance()
            node = ("binary", "and", node, self.parse_equality())
        return node

    def parse_equality(self):
        node = self.parse_relational()
        while self.peek() in (("sym", "="), ("sym", "!=")):
            op = self.advance()[1]
            node = ("binary", op, node, self.parse_relational())
        return node

    def parse_relational(self):
        node = self.parse_additive()
        while self.peek() in (("sym", "<"), ("sym", ">"),
                              ("sym", "<="), ("sym", ">=")):
            op = self.advance()[1]
            node = ("binary", op, node, self.parse_additive())
        return node

    def parse_additive(self):
        node = self.parse_multiplicative()
        while self.peek() in (("sym", "+"), ("sym", "-")):
            op = self.advance()[1]
            node = ("binary", op, node, self.parse_multiplicative())
        return node

    def parse_multiplicative(self):
        node = self.parse_unary()
        while True:
            tok = self.peek()
            if tok == ("sym", "*"):
                op = "*"
            elif tok == ("name", "div"):
                op = "div"
            elif tok == ("name", "mod"):
                op = "mod"
            else:
                return node
            self.advance()
            node = ("binary", op, node, self.parse_unary())

    def parse_unary(self):
        if self.peek() == ("sym", "-"):
            self.advance()
            return ("neg", self.parse_unary())
        return self.parse_union()

    def parse_union(self):
        node = self.parse_path_expr()
        while self.peek() == ("sym", "|"):
            self.advance()
            node = ("union", node, self.parse_path_expr())
        return node

    def _starts_step(self):
        tok = self.peek()
        if tok in (("sym", "."), ("sym", ".."), ("sym", "@"), ("sym", "*")):
            return True
        if tok[0] != "name":
            return False
        nxt = self.peek(1)
        if nxt == ("sym", "::"):
            return True
        if nxt == ("sym", "("):
            return tok[1] in NODE_TYPES
        if nxt == ("sym", ":"):
            third = self.peek(2)
            if third == ("sym", "*"):
                return True
            if third[0] == "name":
                return self.peek(3) != ("sym", "(")
            return False
        return True

    def parse_path_expr(self):
        tok = self.peek()
        if tok == ("sym", "/") or tok == ("sym", "//"):
            self.advance()
            steps = []
            if tok[1] == "//":
                steps.append(_DOS_STEP)
                if not self._starts_step():
                    raise XPathError("SYNTAX_ERROR")
            if self._starts_step():
                steps.extend(self.parse_steps())
            return ("path", True, steps)
        if self._starts_step():
            return ("path", False, self.parse_steps())
        base = self.parse_primary()
        preds = self.parse_predicates()
        if preds:
            base = ("filter", base, preds)
        tok = self.peek()
        if tok == ("sym", "/") or tok == ("sym", "//"):
            self.advance()
            steps = []
            if tok[1] == "//":
                steps.append(_DOS_STEP)
            if not self._starts_step():
                raise XPathError("SYNTAX_ERROR")
            steps.extend(self.parse_steps())
            return ("pathexpr", base, steps)
        return base

    def parse_steps(self):
        steps = [self.parse_step()]
        while self.peek() in (("sym", "/"), ("sym", "//")):
            if self.advance()[1] == "//":
                steps.append(_DOS_STEP)
            steps.append(self.parse_step())
        return steps

    def parse_step(self):
        tok = self.peek()
        if tok == ("sym", "."):
            self.advance()
            return ("self", ("type", "node"), self.parse_predicates())
        if tok == ("sym", ".."):
            self.advance()
            return ("parent", ("type", "node"), self.parse_predicates())
        axis = "child"
        if tok == ("sym", "@"):
            self.advance()
            axis = "attribute"
        elif tok[0] == "name" and self.peek(1) == ("sym", "::"):
            if tok[1] not in AXES:
                raise XPathError("SYNTAX_ERROR")
            axis = tok[1]
            self.advance()
            self.advance()
        test = self.parse_nodetest()
        return (axis, test, self.parse_predicates())

    def parse_nodetest(self):
        tok = self.advance()
        if tok == ("sym", "*"):
            return ("star",)
        if tok[0] != "name":
            raise XPathError("SYNTAX_ERROR")
        if self.peek() == ("sym", "("):
            if tok[1] not in NODE_TYPES:
                raise XPathError("SYNTAX_ERROR")
            self.advance()
            if tok[1] == "processing-instruction":
                if self.peek()[0] == "str":
                    target = self.advance()[1]
                    self.expect(")")
                    return ("pi", target)
                self.expect(")")
                return ("pi", None)
            self.expect(")")
            return ("type", tok[1])
        if self.peek() == ("sym", ":"):
            self.advance()
            tok2 = self.advance()
            if tok2 == ("sym", "*"):
                return ("pstar", tok[1])
            if tok2[0] != "name":
                raise XPathError("SYNTAX_ERROR")
            return ("name", tok[1], tok2[1])
        return ("name", None, tok[1])

    def parse_predicates(self):
        preds = []
        while self.peek() == ("sym", "["):
            self.advance()
            preds.append(self.parse_expr())
            self.expect("]")
        return preds

    def parse_qname(self):
        tok = self.advance()
        if tok[0] != "name":
            raise XPathError("SYNTAX_ERROR")
        if self.peek() == ("sym", ":"):
            self.advance()
            tok2 = self.advance()
            if tok2[0] != "name":
                raise XPathError("SYNTAX_ERROR")
            return (tok[1], tok2[1])
        return (None, tok[1])

    def parse_primary(self):
        tok = self.peek()
        if tok == ("sym", "("):
            self.advance()
            expr = self.parse_expr()
            self.expect(")")
            return expr
        if tok[0] == "str":
            self.advance()
            return ("literal", tok[1])
        if tok[0] == "num":
            self.advance()
            return ("number", tok[1])
        if tok == ("sym", "$"):
            self.advance()
            return ("variable", self.parse_qname())
        if tok[0] == "name":
            qname = self.parse_qname()
            self.expect("(")
            args = []
            if self.peek() != ("sym", ")"):
                args.append(self.parse_expr())
                while self.peek() == ("sym", ","):
                    self.advance()
                    args.append(self.parse_expr())
            self.expect(")")
            return ("call", qname, args)
        raise XPathError("SYNTAX_ERROR")


# ---------------------------------------------------------------- values

class Context(object):
    __slots__ = ("node", "position", "size")

    def __init__(self, node, position, size):
        self.node = node
        self.position = position
        self.size = size


def string_value(node):
    if node.kind in ("text", "comment", "pi", "attribute", "namespace"):
        return node.value
    parts = []
    stack = [node]
    while stack:
        current = stack.pop()
        if current.kind == "text":
            parts.append(current.value)
        else:
            stack.extend(reversed(current.children))
    return "".join(parts)


def format_number(x):
    if math.isnan(x):
        return "NaN"
    if math.isinf(x):
        return "Infinity" if x > 0 else "-Infinity"
    if x == 0:
        return "0"
    if x.is_integer() and abs(x) < 1e21:
        return str(int(x))
    return repr(x)


def parse_number(s):
    text = s.strip(WS)
    if re.fullmatch(r"-?(?:\d+(?:\.\d*)?|\.\d+)", text):
        return float(text)
    return math.nan


def to_string(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return format_number(value)
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        if not value:
            return ""
        return string_value(min(value, key=lambda n: n.order))
    raise XPathError("TYPE_ERROR")


def to_number(value):
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, float):
        return value
    if isinstance(value, str):
        return parse_number(value)
    if isinstance(value, list):
        return parse_number(to_string(value))
    raise XPathError("TYPE_ERROR")


def to_boolean(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return value != 0 and not math.isnan(value)
    if isinstance(value, str):
        return len(value) > 0
    if isinstance(value, list):
        return len(value) > 0
    raise XPathError("TYPE_ERROR")


def doc_sorted(nodes):
    return sorted(nodes, key=lambda n: n.order)


def dedupe_sort(nodes):
    seen = set()
    out = []
    for node in doc_sorted(nodes):
        if node.order not in seen:
            seen.add(node.order)
            out.append(node)
    return out


# ---------------------------------------------------------------- axes

def axis_nodes(node, axis, doc):
    if axis == "self":
        return [node]
    if axis == "child":
        return list(node.children)
    if axis == "parent":
        return [node.parent] if node.parent is not None else []
    if axis == "attribute":
        return list(node.attributes)
    if axis == "namespace":
        return list(node.ns_nodes)
    if axis == "descendant" or axis == "descendant-or-self":
        out = [node] if axis == "descendant-or-self" else []

        def walk(n):
            for c in n.children:
                out.append(c)
                walk(c)

        walk(node)
        return out
    if axis == "ancestor" or axis == "ancestor-or-self":
        out = [node] if axis == "ancestor-or-self" else []
        p = node.parent
        while p is not None:
            out.append(p)
            p = p.parent
        return out
    if axis == "following-sibling" or axis == "preceding-sibling":
        if node.parent is None:
            return []
        sibs = node.parent.children
        i = sibs.index(node)
        if axis == "following-sibling":
            return sibs[i + 1:]
        return list(reversed(sibs[:i]))
    if axis == "following":
        end = node.subtree_end
        return [n for n in doc.content if n.order > end]
    if axis == "preceding":
        ancestors = set()
        p = node.parent
        while p is not None:
            ancestors.add(p.order)
            p = p.parent
        start = node.order
        return [n for n in reversed(doc.content)
                if n.order < start and n.order not in ancestors]
    raise XPathError("SYNTAX_ERROR")


def resolve_prefix(prefix, doc):
    if prefix == "xml":
        return XML_NS
    uri = doc.expr_ns.get(prefix)
    if uri is None:
        raise XPathError("UNDEFINED_PREFIX")
    return uri


def match_test(node, test, axis, doc):
    kind = test[0]
    if kind == "type":
        name = test[1]
        if name == "node":
            return True
        if name == "text":
            return node.kind == "text"
        return node.kind == "comment"
    if kind == "pi":
        return node.kind == "pi" and (test[1] is None or node.target == test[1])
    if axis == "attribute":
        principal = "attribute"
    elif axis == "namespace":
        principal = "namespace"
    else:
        principal = "element"
    if node.kind != principal:
        return False
    if kind == "star":
        return True
    if kind == "pstar":
        uri = resolve_prefix(test[1], doc)
        return (node.ns_uri or "") == uri
    # ("name", prefix, local)
    _, prefix, local = test
    if node.kind == "namespace":
        if prefix is not None:
            resolve_prefix(prefix, doc)
            return False
        return node.ns_prefix == local
    if prefix is None:
        return not node.ns_uri and node.tag == local
    uri = resolve_prefix(prefix, doc)
    return node.tag == local and (node.ns_uri or "") == uri


def apply_predicates(nodes, preds, ctx, doc):
    for pred in preds:
        size = len(nodes)
        kept = []
        for index, node in enumerate(nodes):
            sub = Context(node, index + 1, size)
            value = eval_ast(pred, sub, doc)
            if isinstance(value, bool):
                ok = value
            elif isinstance(value, float):
                ok = not math.isnan(value) and value == index + 1
            elif isinstance(value, list):
                ok = len(value) > 0
            else:
                ok = len(value) > 0
            if ok:
                kept.append(node)
        nodes = kept
    return nodes


def apply_steps(start, steps, ctx, doc):
    current = list(start)
    for axis, test, preds in steps:
        out = []
        for node in current:
            matched = [m for m in axis_nodes(node, axis, doc)
                       if match_test(m, test, axis, doc)]
            out.extend(apply_predicates(matched, preds, ctx, doc))
        current = dedupe_sort(out)
    return current


# ---------------------------------------------------------------- operators

def xpath_div(a, b):
    if math.isnan(a) or math.isnan(b):
        return math.nan
    if b == 0:
        if a == 0:
            return math.nan
        sign = math.copysign(1.0, a) * math.copysign(1.0, b)
        return math.inf if sign > 0 else -math.inf
    if math.isinf(b):
        return math.copysign(0.0, a) * math.copysign(1.0, b)
    return a / b


def xpath_mod(a, b):
    if math.isnan(a) or math.isnan(b) or math.isinf(a) or b == 0:
        return math.nan
    if math.isinf(b):
        return a
    return math.fmod(a, b)


def xpath_round(x):
    if math.isnan(x) or math.isinf(x):
        return x
    r = float(math.floor(x + 0.5))
    if r == 0 and math.copysign(1.0, x) < 0:
        return -0.0
    return r


def compare_equality(left, right, negate):
    if isinstance(left, list) and isinstance(right, list):
        for a in left:
            sa = string_value(a)
            for b in right:
                if (sa == string_value(b)) != negate:
                    return True
        return False
    if isinstance(left, list) or isinstance(right, list):
        nodes = left if isinstance(left, list) else right
        other = right if isinstance(left, list) else left
        if isinstance(other, bool):
            return (to_boolean(nodes) != other) if negate \
                else (to_boolean(nodes) == other)
        if isinstance(other, float):
            return any((to_number(string_value(n)) == other) != negate
                       for n in nodes)
        text = to_string(other)
        return any((string_value(n) == text) != negate for n in nodes)
    if isinstance(left, bool) or isinstance(right, bool):
        result = to_boolean(left) == to_boolean(right)
    elif isinstance(left, float) or isinstance(right, float):
        result = to_number(left) == to_number(right)
    else:
        result = to_string(left) == to_string(right)
    return result != negate


_REL_OPS = {"<": operator.lt, "<=": operator.le,
            ">": operator.gt, ">=": operator.ge}


def compare_relational(left, right, op):
    fn = _REL_OPS[op]
    if isinstance(left, list) and isinstance(right, list):
        return any(fn(to_number(string_value(a)), to_number(string_value(b)))
                   for a in left for b in right)
    if isinstance(left, list):
        rn = to_number(right)
        return any(fn(to_number(string_value(a)), rn) for a in left)
    if isinstance(right, list):
        ln = to_number(left)
        return any(fn(ln, to_number(string_value(b))) for b in right)
    return fn(to_number(left), to_number(right))


# ---------------------------------------------------------------- functions

def _split_ws(text):
    text = text.strip(WS)
    if not text:
        return []
    return re.split(r"[ \t\r\n]+", text)


def _req_nodeset(value):
    if not isinstance(value, list):
        raise XPathError("TYPE_ERROR")
    return value


def _first_node(value):
    nodes = _req_nodeset(value)
    return min(nodes, key=lambda n: n.order) if nodes else None


def _expanded_name(node):
    if node.kind in ("element", "attribute"):
        return "%s:%s" % (node.prefix, node.tag) if node.prefix else node.tag
    if node.kind == "namespace":
        return node.ns_prefix
    if node.kind == "pi":
        return node.target
    return ""


def _local_name(node):
    if node.kind in ("element", "attribute"):
        return node.tag
    if node.kind == "namespace":
        return node.ns_prefix
    if node.kind == "pi":
        return node.target
    return ""


def _namespace_uri(node):
    if node.kind in ("element", "attribute"):
        return node.ns_uri or ""
    return ""


def fn_last(args, ctx, doc):
    return float(ctx.size)


def fn_position(args, ctx, doc):
    return float(ctx.position)


def fn_count(args, ctx, doc):
    return float(len(_req_nodeset(args[0])))


def fn_id(args, ctx, doc):
    value = args[0]
    tokens = []
    if isinstance(value, list):
        for node in doc_sorted(value):
            tokens.extend(_split_ws(string_value(node)))
    else:
        tokens.extend(_split_ws(to_string(value)))
    seen = set()
    out = []
    for token in tokens:
        for element in doc.id_map.get(token, ()):
            if element.order not in seen:
                seen.add(element.order)
                out.append(element)
    return doc_sorted(out)


def fn_local_name(args, ctx, doc):
    node = _first_node(args[0]) if args else ctx.node
    return "" if node is None else _local_name(node)


def fn_namespace_uri(args, ctx, doc):
    node = _first_node(args[0]) if args else ctx.node
    return "" if node is None else _namespace_uri(node)


def fn_name(args, ctx, doc):
    node = _first_node(args[0]) if args else ctx.node
    return "" if node is None else _expanded_name(node)


def fn_string(args, ctx, doc):
    if args:
        return to_string(args[0])
    return string_value(ctx.node)


def fn_concat(args, ctx, doc):
    return "".join(to_string(a) for a in args)


def fn_starts_with(args, ctx, doc):
    return to_string(args[0]).startswith(to_string(args[1]))


def fn_contains(args, ctx, doc):
    return to_string(args[1]) in to_string(args[0])


def fn_substring_before(args, ctx, doc):
    text, needle = to_string(args[0]), to_string(args[1])
    i = text.find(needle)
    return "" if i < 0 else text[:i]


def fn_substring_after(args, ctx, doc):
    text, needle = to_string(args[0]), to_string(args[1])
    i = text.find(needle)
    return "" if i < 0 else text[i + len(needle):]


def fn_substring(args, ctx, doc):
    text = to_string(args[0])
    start = xpath_round(to_number(args[1]))
    end = math.inf
    if len(args) == 3:
        end = start + xpath_round(to_number(args[2]))
    return "".join(ch for i, ch in enumerate(text)
                   if i + 1 >= start and i + 1 < end)


def fn_string_length(args, ctx, doc):
    return float(len(to_string(args[0]) if args else string_value(ctx.node)))


def fn_normalize_space(args, ctx, doc):
    text = to_string(args[0]) if args else string_value(ctx.node)
    return " ".join(_split_ws(text))


def fn_translate(args, ctx, doc):
    text, frm, to = to_string(args[0]), to_string(args[1]), to_string(args[2])
    out = []
    for ch in text:
        i = frm.find(ch)
        if i < 0:
            out.append(ch)
        elif i < len(to):
            out.append(to[i])
    return "".join(out)


def fn_boolean(args, ctx, doc):
    return to_boolean(args[0])


def fn_not(args, ctx, doc):
    return not to_boolean(args[0])


def fn_true(args, ctx, doc):
    return True


def fn_false(args, ctx, doc):
    return False


def fn_lang(args, ctx, doc):
    wanted = to_string(args[0]).lower()
    node = ctx.node
    if node.kind in ("attribute", "namespace"):
        node = node.parent
    while node is not None:
        if node.kind == "element":
            for attr in node.attributes:
                if attr.tag == "lang" and attr.ns_uri == XML_NS:
                    have = attr.value.lower()
                    return have == wanted or have.startswith(wanted + "-")
        node = node.parent
    return False


def fn_number(args, ctx, doc):
    if args:
        return to_number(args[0])
    return parse_number(string_value(ctx.node))


def fn_sum(args, ctx, doc):
    total = 0.0
    for node in _req_nodeset(args[0]):
        total += to_number(string_value(node))
    return total


def fn_floor(args, ctx, doc):
    x = to_number(args[0])
    if math.isnan(x) or math.isinf(x):
        return x
    r = float(math.floor(x))
    if r == 0 and math.copysign(1.0, x) < 0:
        return -0.0
    return r


def fn_ceiling(args, ctx, doc):
    x = to_number(args[0])
    if math.isnan(x) or math.isinf(x):
        return x
    r = float(math.ceil(x))
    if r == 0 and math.copysign(1.0, x) < 0:
        return -0.0
    return r


def fn_round(args, ctx, doc):
    return xpath_round(to_number(args[0]))


FUNCTIONS = {
    "last": (0, 0, fn_last),
    "position": (0, 0, fn_position),
    "count": (1, 1, fn_count),
    "id": (1, 1, fn_id),
    "local-name": (0, 1, fn_local_name),
    "namespace-uri": (0, 1, fn_namespace_uri),
    "name": (0, 1, fn_name),
    "string": (0, 1, fn_string),
    "concat": (2, None, fn_concat),
    "starts-with": (2, 2, fn_starts_with),
    "contains": (2, 2, fn_contains),
    "substring-before": (2, 2, fn_substring_before),
    "substring-after": (2, 2, fn_substring_after),
    "substring": (2, 3, fn_substring),
    "string-length": (0, 1, fn_string_length),
    "normalize-space": (0, 1, fn_normalize_space),
    "translate": (3, 3, fn_translate),
    "boolean": (1, 1, fn_boolean),
    "not": (1, 1, fn_not),
    "true": (0, 0, fn_true),
    "false": (0, 0, fn_false),
    "lang": (1, 1, fn_lang),
    "number": (0, 1, fn_number),
    "sum": (1, 1, fn_sum),
    "floor": (1, 1, fn_floor),
    "ceiling": (1, 1, fn_ceiling),
    "round": (1, 1, fn_round),
}


def call_function(qname, arg_asts, ctx, doc):
    prefix, local = qname
    if prefix is not None:
        resolve_prefix(prefix, doc)
        raise XPathError("UNKNOWN_FUNCTION")
    spec = FUNCTIONS.get(local)
    if spec is None:
        raise XPathError("UNKNOWN_FUNCTION")
    lo, hi, fn = spec
    if len(arg_asts) < lo or (hi is not None and len(arg_asts) > hi):
        raise XPathError("WRONG_ARITY")
    args = [eval_ast(a, ctx, doc) for a in arg_asts]
    return fn(args, ctx, doc)


# ---------------------------------------------------------------- evaluator

def eval_ast(ast, ctx, doc):
    tag = ast[0]
    if tag == "literal" or tag == "number":
        return ast[1]
    if tag == "variable":
        prefix, _local = ast[1]
        if prefix is not None:
            resolve_prefix(prefix, doc)
        raise XPathError("UNDEFINED_VARIABLE")
    if tag == "neg":
        return -to_number(eval_ast(ast[1], ctx, doc))
    if tag == "union":
        left = eval_ast(ast[1], ctx, doc)
        right = eval_ast(ast[2], ctx, doc)
        if not isinstance(left, list) or not isinstance(right, list):
            raise XPathError("TYPE_ERROR")
        return dedupe_sort(left + right)
    if tag == "binary":
        op = ast[1]
        if op == "or":
            return to_boolean(eval_ast(ast[2], ctx, doc)) or \
                to_boolean(eval_ast(ast[3], ctx, doc))
        if op == "and":
            return to_boolean(eval_ast(ast[2], ctx, doc)) and \
                to_boolean(eval_ast(ast[3], ctx, doc))
        left = eval_ast(ast[2], ctx, doc)
        right = eval_ast(ast[3], ctx, doc)
        if op == "=":
            return compare_equality(left, right, False)
        if op == "!=":
            return compare_equality(left, right, True)
        if op in _REL_OPS:
            return compare_relational(left, right, op)
        a, b = to_number(left), to_number(right)
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op == "div":
            return xpath_div(a, b)
        return xpath_mod(a, b)
    if tag == "call":
        return call_function(ast[1], ast[2], ctx, doc)
    if tag == "filter":
        base = eval_ast(ast[1], ctx, doc)
        if not isinstance(base, list):
            raise XPathError("TYPE_ERROR")
        return apply_predicates(doc_sorted(base), ast[2], ctx, doc)
    if tag == "path":
        start = [doc.root] if ast[1] else [ctx.node]
        return apply_steps(start, ast[2], ctx, doc)
    if tag == "pathexpr":
        base = eval_ast(ast[1], ctx, doc)
        if not isinstance(base, list):
            raise XPathError("TYPE_ERROR")
        return apply_steps(doc_sorted(base), ast[2], ctx, doc)
    raise XPathError("SYNTAX_ERROR")


# ---------------------------------------------------------------- results

def json_number(x):
    if math.isnan(x):
        return "NaN"
    if math.isinf(x):
        return "Infinity" if x > 0 else "-Infinity"
    if x == 0:
        return -0.0 if math.copysign(1.0, x) < 0 else 0
    if x.is_integer() and abs(x) < 1e15:
        return int(x)
    return x


def render(value):
    if isinstance(value, bool):
        return {"type": "boolean", "value": value}
    if isinstance(value, float):
        return {"type": "number", "value": json_number(value)}
    if isinstance(value, str):
        return {"type": "string", "value": value}
    return {"type": "nodeset", "value": [n.path for n in value]}


def _validate_step(step, doc):
    _axis, test, preds = step
    if test[0] == "pstar":
        resolve_prefix(test[1], doc)
    elif test[0] == "name" and test[1] is not None:
        resolve_prefix(test[1], doc)
    for pred in preds:
        validate_prefixes(pred, doc)


def validate_prefixes(ast, doc):
    """Reject undefined namespace prefixes before evaluation starts."""
    tag = ast[0]
    if tag == "literal" or tag == "number":
        return
    if tag == "variable":
        if ast[1][0] is not None:
            resolve_prefix(ast[1][0], doc)
        return
    if tag == "call":
        if ast[1][0] is not None:
            resolve_prefix(ast[1][0], doc)
        for arg in ast[2]:
            validate_prefixes(arg, doc)
        return
    if tag == "neg":
        validate_prefixes(ast[1], doc)
        return
    if tag == "union":
        validate_prefixes(ast[1], doc)
        validate_prefixes(ast[2], doc)
        return
    if tag == "binary":
        validate_prefixes(ast[2], doc)
        validate_prefixes(ast[3], doc)
        return
    if tag == "filter":
        validate_prefixes(ast[1], doc)
        for pred in ast[2]:
            validate_prefixes(pred, doc)
        return
    if tag == "path":
        for step in ast[2]:
            _validate_step(step, doc)
        return
    if tag == "pathexpr":
        validate_prefixes(ast[1], doc)
        for step in ast[2]:
            _validate_step(step, doc)
        return


def evaluate(doc, query):
    ast = Parser(lex(query)).parse()
    validate_prefixes(ast, doc)
    value = eval_ast(ast, Context(doc.root, 1, 1), doc)
    return render(value)


def run(fixture):
    if not isinstance(fixture, dict):
        raise ValueError("INVALID_FIXTURE")
    queries = fixture.get("queries")
    if not isinstance(queries, list):
        raise ValueError("INVALID_FIXTURE")
    for query in queries:
        if not isinstance(query, str):
            raise ValueError("INVALID_FIXTURE")
    namespaces = fixture.get("namespaces")
    if namespaces is None:
        namespaces = {}
    if not isinstance(namespaces, dict) or not all(
            isinstance(k, str) and isinstance(v, str)
            for k, v in namespaces.items()):
        raise ValueError("INVALID_FIXTURE")
    doc = build_document(fixture.get("tree"), namespaces)
    results = []
    for query in queries:
        try:
            results.append(evaluate(doc, query))
        except XPathError as exc:
            results.append({"error": exc.code})
        except RecursionError:
            results.append({"error": "SYNTAX_ERROR"})
        except Exception:
            results.append({"error": "SYNTAX_ERROR"})
    return {"results": results, "error": None}
