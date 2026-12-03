"""RFC 9535 JSONPath recursive-descent parser.

Produces an AST consumed by :mod:`jpathq.evaluator`.  Filter expressions are
parsed fully here (precedence ``!`` > ``&&`` > ``||``, parentheses,
comparisons, function calls) and function argument/return type signatures are
checked at compile time per RFC 9535 section 2.4.
"""

__all__ = ["JSONPathError", "parse_jsonpath", "FUNCTIONS"]


class JSONPathError(ValueError):
    """Raised when a JSONPath expression or case is invalid."""


# Function name -> ((arg type, ...), return type).  Types:
#   "V" = ValueType, "N" = NodesType, "L" = LogicalType
FUNCTIONS = {
    "length": (("V",), "V"),
    "count": (("N",), "V"),
    "match": (("V", "V"), "L"),
    "search": (("V", "V"), "L"),
    "value": (("N",), "V"),
}

_INT_MAX = 2 ** 53 - 1
_INT_MIN = -(2 ** 53) + 1
_SURROGATE_MIN, _SURROGATE_MAX = 0xD800, 0xDFFF
_WHITESPACE = " \t\n\r"
_SIMPLE_ESCAPES = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


class _Parser:
    def __init__(self, text):
        self.s = text
        self.n = len(text)
        self.i = 0

    # ---- low-level helpers -------------------------------------------------
    def error(self, msg):
        raise JSONPathError(msg + " at offset " + str(self.i))

    def peek(self, off=0):
        j = self.i + off
        return self.s[j] if j < self.n else ""

    def take(self):
        ch = self.s[self.i]
        self.i += 1
        return ch

    def expect(self, ch):
        if self.peek() != ch:
            self.error("expected " + repr(ch))
        self.i += 1

    def skip_ws(self):
        while self.i < self.n and self.s[self.i] in _WHITESPACE:
            self.i += 1

    def read_hex4(self):
        fragment = self.s[self.i:self.i + 4]
        if len(fragment) != 4 or any(c not in "0123456789abcdefABCDEF" for c in fragment):
            self.error("invalid unicode escape")
        cp = int(fragment, 16)
        self.i += 4
        return cp

    def read_unicode_escape(self):
        cp = self.read_hex4()
        if _SURROGATE_MIN <= cp <= _SURROGATE_MAX:
            # A high surrogate must be immediately followed by a low surrogate.
            if (cp <= 0xDBFF and self.i + 6 <= self.n and self.s[self.i] == "\\"
                    and self.s[self.i + 1] == "u"):
                self.i += 2
                low = self.read_hex4()
                if 0xDC00 <= low <= 0xDFFF:
                    cp = 0x10000 + ((cp - 0xD800) << 10) + (low - 0xDC00)
                else:
                    self.error("lone surrogate in string literal")
            else:
                self.error("lone surrogate in string literal")
        return chr(cp)

    # ---- string literals (RFC 9535 section 2.3.1) --------------------------
    def parse_string(self):
        quote = self.take()
        if quote not in ("'", '"'):
            self.error("expected string literal")
        out = []
        while True:
            ch = self.peek()
            if ch == "":
                self.error("unterminated string literal")
            if ch == quote:
                self.take()
                return "".join(out)
            if ch == "\n" or ch == "\r" or ord(ch) < 0x20:
                self.error("unescaped control character in string literal")
            if ch == "\\":
                self.take()
                e = self.take() if self.peek() else ""
                if e == quote:
                    # Escaping the "other" quote kind is not permitted.
                    self.error("invalid string escape")
                if e == "\\":
                    out.append("\\")
                elif e == "/":
                    out.append("/")
                elif e in _SIMPLE_ESCAPES:
                    out.append(_SIMPLE_ESCAPES[e])
                elif e == "u":
                    out.append(self.read_unicode_escape())
                else:
                    self.error("invalid string escape")
            else:
                out.append(self.take())

    # ---- integer literal (RFC 9535 section 2.3.3) --------------------------
    def read_strict_int(self):
        start = self.i
        negative = self.peek() == "-"
        if negative:
            self.take()
        if not self.peek().isdigit():
            self.error("expected integer")
        if self.peek() == "0":
            self.take()
            # Leading zero (covers 01, -0, -01) is a syntax error.
            if self.peek().isdigit() or negative:
                self.error("leading zeros are not allowed in integers")
        else:
            while self.peek().isdigit():
                self.take()
        token = self.s[start:self.i]
        value = int(token)
        if not _INT_MIN <= value <= _INT_MAX:
            self.error("integer out of allowed range")
        return value

    # ---- top-level query (RFC 9535 section 2.2) ----------------------------
    def parse(self):
        if self.peek() != "$":
            self.error("JSONPath must start with '$'")
        self.take()
        segments = []
        while self.i < self.n:
            ch = self.peek()
            if ch == ".":
                if self.peek(1) == ".":
                    self.i += 2
                    segments.append(("descendant", self.parse_dot_selectors()))
                else:
                    self.take()
                    segments.append(("child", self.parse_dot_selectors()))
            elif ch == "[":
                kind, selectors = self.parse_bracket_segment()
                segments.append((kind, selectors))
            else:
                self.error("unexpected character in JSONPath")
        return segments

    def parse_dot_selectors(self):
        # No whitespace is allowed immediately after '.' or '..'.
        if self.peek() in _WHITESPACE:
            self.error("whitespace is not allowed after '.' or '..'")
        if self.peek() == "*":
            self.take()
            return [("wildcard",)]
        if self.peek() == "[":
            _kind, selectors = self.parse_bracket_segment()
            return selectors
        name = self.read_shorthand_name()
        return [("name", name)]

    def read_shorthand_name(self):
        start = self.i
        ch = self.peek()
        if ch == "" or ch in _WHITESPACE or ch in ".[]*?,:()@$#'\"":
            self.error("expected member name")
        while self.peek() != "" and self.peek() not in _WHITESPACE and self.peek() not in ".[]*?,:()@$#":
            if _SURROGATE_MIN <= ord(self.peek()) <= _SURROGATE_MAX:
                self.error("surrogate code point in member name")
            self.take()
        return self.s[start:self.i]

    # ---- bracketed segment (RFC 9535 section 2.3) --------------------------
    def parse_bracket_segment(self):
        self.expect("[")
        self.skip_ws()
        if self.peek() == "]":
            self.error("empty bracket segment")
        selectors = [self.parse_selector()]
        self.skip_ws()
        while self.peek() == ",":
            self.take()
            self.skip_ws()
            if self.peek() in (",", "]"):
                self.error("empty selector in union")
            selectors.append(self.parse_selector())
            self.skip_ws()
        self.expect("]")
        return "child", selectors

    def parse_selector(self):
        ch = self.peek()
        if ch in ("'", '"'):
            return ("name", self.parse_string())
        if ch == "*":
            self.take()
            return ("wildcard",)
        if ch == "?":
            self.take()
            return ("filter", self.parse_filter())
        if ch == ":":
            return self.parse_slice()
        # Index or slice: look ahead for ':' without consuming digits.
        j = self.i
        if j < self.n and self.s[j] == "-":
            j += 1
        while j < self.n and self.s[j].isdigit():
            j += 1
        if j < self.n and self.s[j] == ":":
            return self.parse_slice()
        return ("index", self.read_strict_int())

    def parse_slice(self):
        start = end = None
        step = None
        if self.peek() != ":":
            start = self.read_strict_int()
        self.skip_ws()
        self.expect(":")
        self.skip_ws()
        if self.peek() != ":" and self.peek() != "]" and self.peek() != ",":
            end = self.read_strict_int()
        self.skip_ws()
        if self.peek() == ":":
            self.take()
            self.skip_ws()
            if self.peek() != "]" and self.peek() != ",":
                step = self.read_strict_int()
            self.skip_ws()
        return ("slice", start, end, step)

    # ---- filter expressions (RFC 9535 sections 2.3.5, 2.4) -----------------
    def parse_filter(self):
        self.skip_ws()
        node = self.parse_or()
        self.skip_ws()
        if self.peek() not in ("]", ",", ")", ""):
            self.error("unexpected token in filter expression")
        return node

    def parse_or(self):
        node = self.parse_and()
        while True:
            self.skip_ws()
            if self.peek() == "|" and self.peek(1) == "|":
                self.i += 2
                right = self.parse_and()
                self.require_logical(node)
                self.require_logical(right)
                node = ("or", node, right)
            else:
                return node

    def parse_and(self):
        node = self.parse_basic()
        while True:
            self.skip_ws()
            if self.peek() == "&" and self.peek(1) == "&":
                self.i += 2
                right = self.parse_basic()
                self.require_logical(node)
                self.require_logical(right)
                node = ("and", node, right)
            else:
                return node

    def parse_basic(self):
        self.skip_ws()
        ch = self.peek()
        if ch == "!":
            self.take()
            node = self.parse_basic()
            self.require_logical(node)
            return ("not", node)
        if ch == "(":
            self.take()
            node = self.parse_or()
            self.skip_ws()
            self.expect(")")
            return node
        return self.parse_comparison()

    def parse_comparison(self):
        left = self.parse_comparable()
        self.skip_ws()
        op = None
        # Two-character operators must be tried before the one-character ones.
        if self.peek() == "=" and self.peek(1) == "=":
            op, self.i = "==", self.i + 2
        elif self.peek() == "!" and self.peek(1) == "=":
            op, self.i = "!=", self.i + 2
        elif self.peek() == "<" and self.peek(1) == "=":
            op, self.i = "<=", self.i + 2
        elif self.peek() == ">" and self.peek(1) == "=":
            op, self.i = ">=", self.i + 2
        elif self.peek() == "<":
            op = "<"
            self.take()
        elif self.peek() == ">":
            op = ">"
            self.take()
        if op is None:
            # Bare test expression: it must itself be LogicalType.
            self.require_logical(left)
            return left
        self.skip_ws()
        right = self.parse_comparable()
        self.require_comparable(left)
        self.require_comparable(right)
        return ("cmp", op, left, right)

    def parse_comparable(self):
        return self.parse_primary()

    @staticmethod
    def expr_type(node):
        tag = node[0]
        if tag in ("and", "or", "not", "exists", "cmp"):
            return "L"
        if tag == "call":
            return FUNCTIONS[node[1]][1]
        if tag == "query":
            # A bare filter-query is an existence test (LogicalType).
            return "L"
        return "V"  # literal

    def require_logical(self, node):
        if self.expr_type(node) != "L":
            self.error("test expression must be LogicalType")

    def require_comparable(self, node):
        tag = node[0]
        if tag == "query":
            if not node[2]:
                self.error("comparison operand must be a singular query")
        elif tag == "call":
            if FUNCTIONS[node[1]][1] != "V":
                self.error("comparison operand must be a ValueType expression")
        elif tag != "literal":
            self.error("invalid comparison operand")
    def parse_primary(self):
        ch = self.peek()
        if ch in ("'", '"'):
            return ("literal", self.parse_string())
        if ch == "@" or ch == "$":
            return self.parse_filter_query()
        if ch == "-" or ch.isdigit():
            return ("literal", self.read_number())
        if ch in ("[", "{"):
            return ("literal", self.read_json_literal())
        if ch.isalpha() or ch == "_":
            word = self.read_identifier()
            if word == "true":
                return ("literal", True)
            if word == "false":
                return ("literal", False)
            if word == "null":
                return ("literal", None)
            if self.peek() != "(":
                self.error("unknown identifier " + repr(word))
            return self.parse_call(word)
        self.error("expected filter expression")

    def read_json_literal(self):
        """Parse a RFC 9535 literal array or object (section 2.3.5.1)."""
        opener = self.take()
        closer = "]" if opener == "[" else "}"
        self.skip_ws()
        if opener == "[":
            items = []
            if self.peek() != closer:
                items.append(self.read_literal_value())
                self.skip_ws()
                while self.peek() == ",":
                    self.take()
                    self.skip_ws()
                    items.append(self.read_literal_value())
                    self.skip_ws()
            self.expect(closer)
            return items
        members = {}
        if self.peek() != closer:
            key = self.parse_string()
            self.skip_ws()
            self.expect(":")
            self.skip_ws()
            members[key] = self.read_literal_value()
            self.skip_ws()
            while self.peek() == ",":
                self.take()
                self.skip_ws()
                key = self.parse_string()
                self.skip_ws()
                self.expect(":")
                self.skip_ws()
                members[key] = self.read_literal_value()
                self.skip_ws()
        self.expect(closer)
        return members

    def read_literal_value(self):
        ch = self.peek()
        if ch in ("'", '"'):
            return self.parse_string()
        if ch == "-" or ch.isdigit():
            return self.read_number()
        if ch in ("[", "{"):
            return self.read_json_literal()
        if ch.isalpha() or ch == "_":
            word = self.read_identifier()
            if word == "true":
                return True
            if word == "false":
                return False
            if word == "null":
                return None
        self.error("invalid literal value")

    def read_identifier(self):
        start = self.i
        while self.peek() != "" and (self.peek().isalnum() or self.peek() == "_"):
            self.take()
        if start == self.i:
            self.error("expected identifier")
        return self.s[start:self.i]

    def parse_call(self, name):
        if name not in FUNCTIONS:
            self.error("unknown function " + repr(name))
        arg_types, _ret = FUNCTIONS[name]
        self.expect("(")
        args = []
        self.skip_ws()
        if self.peek() != ")":
            args.append(self.parse_call_arg())
            self.skip_ws()
            while self.peek() == ",":
                self.take()
                self.skip_ws()
                args.append(self.parse_call_arg())
                self.skip_ws()
        self.expect(")")
        if len(args) != len(arg_types):
            self.error("function " + repr(name) + " has wrong number of arguments")
        for arg, want in zip(args, arg_types):
            self.check_call_arg(name, arg, want)
        return ("call", name, args)

    def parse_call_arg(self):
        ch = self.peek()
        if ch == "@" or ch == "$":
            return self.parse_filter_query()
        if ch in ("'", '"'):
            return ("literal", self.parse_string())
        if ch == "-" or ch.isdigit():
            return ("literal", self.read_number())
        if ch in ("[", "{"):
            return ("literal", self.read_json_literal())
        if ch.isalpha() or ch == "_":
            word = self.read_identifier()
            if word == "true":
                return ("literal", True)
            if word == "false":
                return ("literal", False)
            if word == "null":
                return ("literal", None)
            if self.peek() == "(":
                return self.parse_call(word)
        self.error("invalid function argument")

    def check_call_arg(self, fname, arg, want):
        tag = arg[0]
        if want == "N":
            if tag != "query":
                self.error("function " + repr(fname) + " argument must be a NodesType query")
            return
        if want == "V":
            if tag == "query":
                if not arg[2]:
                    self.error("function " + repr(fname) + " ValueType argument must be singular")
            elif tag == "call":
                if FUNCTIONS[arg[1]][1] != "V":
                    self.error("function " + repr(fname) + " argument must be ValueType")
            elif tag != "literal":
                self.error("function " + repr(fname) + " argument must be ValueType")
            return
        if self.expr_type(arg) != "L":
            self.error("function " + repr(fname) + " argument must be LogicalType")

    def parse_filter_query(self):
        root = self.take()  # '@' or '$'
        singular = True
        segments = []
        while True:
            ch = self.peek()
            if ch == ".":
                if self.peek(1) == ".":
                    self.i += 2
                    singular = False
                    sels = self.parse_dot_selectors()
                    segments.append(("descendant", sels))
                else:
                    self.take()
                    sels = self.parse_dot_selectors()
                    segments.append(("child", sels))
            elif ch == "[":
                _kind, sels = self.parse_bracket_segment()
                segments.append(("child", sels))
            else:
                break
            for sel in sels:
                if sel[0] not in ("name", "index"):
                    singular = False
        return ("query", root, singular, segments)

    def read_number(self):
        start = self.i
        if self.peek() == "-":
            self.take()
        if self.peek() == "":
            self.error("invalid number")
        while self.peek().isdigit():
            self.take()
        is_float = False
        if self.peek() == "." and self.peek(1).isdigit():
            is_float = True
            self.take()
            while self.peek().isdigit():
                self.take()
        if self.peek() in ("e", "E"):
            is_float = True
            self.take()
            if self.peek() in ("+", "-"):
                self.take()
            if not self.peek().isdigit():
                self.error("invalid number exponent")
            while self.peek().isdigit():
                self.take()
        token = self.s[start:self.i]
        if token == "-" or not token:
            self.error("invalid number")
        return float(token) if is_float else int(token)


def parse_jsonpath(expr):
    """Parse a JSONPath string into an AST segment list."""
    if not isinstance(expr, str) or not expr:
        raise JSONPathError("JSONPath must be a non-empty string starting with '$'")
    if not expr.startswith("$"):
        raise JSONPathError("JSONPath must start with '$'")
    if expr != expr.strip() or any(c not in _WHITESPACE and c.isspace() for c in expr):
        raise JSONPathError("leading/trailing or illegal whitespace in JSONPath")
    return _Parser(expr).parse()
