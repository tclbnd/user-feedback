"""Selectors Level 4 subset engine for the csssel extraction service.

The public entry point is :func:`evaluate`, which keeps the historical
request/response contract used by ``csssel_check.py``:

    evaluate(fixture) -> {"results": [
        {"selector": q, "ids": [...], "specificity": [a, b, c]} |
        {"selector": q, "error": CODE}, ...]}

Every query is one compound/complex selector (comma lists are only accepted
inside the functional pseudo-classes that the standard allows).  Hits are
returned in document pre-order and each element id appears at most once.

Supported surface (see README.md "Standards"):

* type / universal / ``#id`` / ``.class`` selectors;
* attribute selectors with ``= ~= |= ^= $= *=`` and the ``i`` / ``s``
  case flags; identifiers and string values follow the CSS Syntax Level 3
  token rules, including backslash escapes and non-ASCII characters;
* descendant (whitespace), child (``>``), next-sibling (``+``) and
  subsequent-sibling (``~``) combinators;
* structural pseudo-classes ``:root``, `` :empty``, ``:first/last/only-child``
  and ``:first/last/only-of-type``;
* ``:nth-child`` / ``:nth-last-child`` / ``:nth-of-type`` /
  ``:nth-last-of-type`` with the full ``An+B`` grammar (``odd``/``even``,
  integers, ``n`` coefficients, signed offsets and whitespace) and the
  Level 4 ``of <complex-selector-list>`` clause;
* parameterised logical conditions ``:is()``, ``:where()``, ``:not()``
  (complex selector lists) and ``:has()`` with relative selector lists
  (leading ``>`` / ``+`` / ``~`` or implicit descendant).

Diagnostic codes: ``SYNTAX`` (grammar does not hold), ``UNSUPPORTED``
(pseudo-class/pseudo-element or combinator outside the agreed subset),
``BAD_NTH`` (malformed position expression), ``NESTED_HAS`` (a ``:has()``
argument contains another ``:has()``).
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Diagnostic codes
# ---------------------------------------------------------------------------

SYNTAX = "SYNTAX"
UNSUPPORTED = "UNSUPPORTED"
BAD_NTH = "BAD_NTH"
NESTED_HAS = "NESTED_HAS"
BAD_FIXTURE = "BAD_FIXTURE"


class SelectorError(Exception):
    """A per-query diagnostic; ``code`` is one of the public error codes."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------------------
# CSS Syntax Level 3 / Selectors Level 3 identifier and string lexing
# ---------------------------------------------------------------------------

WHITESPACE = " \t\r\n\f"
_HEX = frozenset("0123456789abcdefABCDEF")


def _is_ws(c):
    return c is not None and c in WHITESPACE


def _is_ascii_alpha(c):
    return ("a" <= c <= "z") or ("A" <= c <= "Z")


def _ident_start_char(c):
    """A ``nmstart`` character: ``_``, ASCII letter, non-ASCII or escape."""
    return c == "_" or _is_ascii_alpha(c) or ord(c) > 127 or c == "\\"


def _ident_part_char(c):
    """A ``nmchar`` character: ``nmstart`` plus digits and ``-``."""
    return (
        c == "_"
        or c == "-"
        or _is_ascii_alpha(c)
        or ("0" <= c <= "9")
        or ord(c) > 127
        or c == "\\"
    )


def ident_start_at(s, i):
    """True when ``s[i:]`` begins a CSS identifier (optionally leading ``-``)."""
    n = len(s)
    if i >= n:
        return False
    c = s[i]
    if c == "-":
        if i + 1 >= n:
            return False
        d = s[i + 1]
        return d == "-" or _ident_start_char(d)
    return _ident_start_char(c)


def decode_escape(s, i):
    """Decode a CSS escape starting at ``s[i] == '\\\\'``.

    Returns ``(decoded_character, next_index)``.  A hex escape consumes up to
    six hex digits and one optional trailing whitespace separator.
    """
    n = len(s)
    j = i + 1
    if j >= n:
        return "\\", j
    c = s[j]
    if c in _HEX:
        k = j
        while k < n and k < j + 6 and s[k] in _HEX:
            k += 1
        code = int(s[j:k], 16)
        if k < n and _is_ws(s[k]):
            k += 1  # one whitespace terminator is part of the escape
        if code == 0:
            return "�", k
        try:
            return chr(code), k
        except (ValueError, OverflowError):
            return "�", k
    # Any other escaped character stands for itself.
    return c, j + 1


def read_ident(s, i):
    """Read and unescape a CSS identifier starting at ``i``."""
    n = len(s)
    out = []
    while i < n:
        c = s[i]
        if c == "\\":
            ch, i = decode_escape(s, i)
            out.append(ch)
        elif _ident_part_char(c):
            out.append(c)
            i += 1
        else:
            break
    return "".join(out), i


def read_string(s, i):
    """Read a quoted CSS string starting at the quote character ``s[i]``."""
    quote = s[i]
    n = len(s)
    i += 1
    out = []
    while i < n:
        c = s[i]
        if c == quote:
            return "".join(out), i + 1
        if c == "\\":
            nxt = s[i + 1] if i + 1 < n else ""
            if nxt in "\n\r\f":  # escaped newline = line continuation
                i += 1
                if s[i] == "\r" and i + 1 < n and s[i + 1] == "\n":
                    i += 2
                else:
                    i += 1
                continue
            ch, i = decode_escape(s, i)
            out.append(ch)
        else:
            out.append(c)
            i += 1
    raise SelectorError(SYNTAX)


def ascii_lower(value):
    """ASCII-only case folding used by the attribute ``i`` flag."""
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in value)


# ---------------------------------------------------------------------------
# Selector parser
#
# AST shapes (tuples, all plain data):
#   Compound(simples, comb)   comb is None for the first compound of a chain
#   ("tag", name)             name == "*" is the universal selector
#   ("id", name) / ("class", name)
#   ("attr", name, op, value, flag)
#                             op is None for presence; value is None then
#                             flag is None in that case
#   ("pseudo", name, payload)
#       payload = None
#       payload = ("list", [steps, ...])          :is/:where/:not
#       payload = ("rels", [(comb, steps), ...])  :has
#       payload = ("nth", (a, b, [steps, ...]))   :nth-*
# A selector is a list[Compound] (a complex selector chain).
# ---------------------------------------------------------------------------

PLAIN_PSEUDOS = frozenset(
    {
        "root",
        "empty",
        "first-child",
        "last-child",
        "only-child",
        "first-of-type",
        "last-of-type",
        "only-of-type",
    }
)
LIST_PSEUDOS = frozenset({"is", "where", "not"})
NTH_PSEUDOS = frozenset(
    {
        "nth-child",
        "nth-last-child",
        "nth-of-type",
        "nth-last-of-type",
    }
)
FUNCTIONAL_PSEUDOS = LIST_PSEUDOS | NTH_PSEUDOS | {"has"}


class Compound:
    __slots__ = ("simples", "comb")

    def __init__(self, simples, comb=None):
        self.simples = simples
        self.comb = comb

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"Compound({self.simples!r}, comb={self.comb!r})"


class Parser:
    def __init__(self, text):
        self.s = text
        self.n = len(text)
        self.i = 0
        # >0 while parsing the argument list of an outer :has(); encountering
        # another :has() in that region is the agreed NESTED_HAS violation.
        self.has_depth = 0

    # -- basic stream helpers ------------------------------------------------

    def peek(self, off=0):
        j = self.i + off
        return self.s[j] if j < self.n else None

    def skip_ws(self):
        while self.i < self.n and self.s[self.i] in WHITESPACE:
            self.i += 1

    def skip_ws_comments(self):
        """Skip whitespace and ``/* ... */`` comments (comments may nest? no)."""
        while True:
            self.skip_ws()
            if self.s.startswith("/*", self.i):
                end = self.s.find("*/", self.i + 2)
                if end == -1:
                    raise SelectorError(SYNTAX)
                self.i = end + 2
            else:
                break

    def skip_comments_inline(self):
        """Skip comments only; surrounding whitespace stays a combinator."""
        while self.s.startswith("/*", self.i):
            end = self.s.find("*/", self.i + 2)
            if end == -1:
                raise SelectorError(SYNTAX)
            self.i = end + 2

    def read_ident_required(self):
        if not ident_start_at(self.s, self.i):
            raise SelectorError(SYNTAX)
        name, self.i = read_ident(self.s, self.i)
        return name

    def expect_rparen(self):
        self.skip_ws_comments()
        if self.peek() != ")":
            raise SelectorError(SYNTAX)
        self.i += 1

    # -- top-level entry -----------------------------------------------------

    def parse_query(self):
        self.skip_ws_comments()
        if self.i >= self.n:
            raise SelectorError(SYNTAX)
        steps = self.parse_complex()
        self.skip_ws_comments()
        if self.i != self.n:
            # Stray token (notably a top-level comma): one query is one
            # complex selector; lists live inside functional pseudos.
            raise SelectorError(SYNTAX)
        return steps

    def parse_complex_list(self):
        """Parse a comma-separated list of complex selectors up to ``)``."""
        branches = []
        while True:
            self.skip_ws_comments()
            if self.peek() == ")":
                break
            branches.append(self.parse_complex())
            self.skip_ws_comments()
            ch = self.peek()
            if ch == ",":
                self.i += 1
                self.skip_ws_comments()
                if self.peek() in (None, ")"):
                    raise SelectorError(SYNTAX)  # trailing comma
                continue
            if ch == ")":
                break
            raise SelectorError(SYNTAX)
        if not branches:
            raise SelectorError(SYNTAX)
        return branches

    def parse_relative_list(self):
        """Parse the ``<relative-selector-list>`` argument of ``:has()``."""
        rels = []
        while True:
            self.skip_ws_comments()
            if self.peek() == ")":
                break
            comb = " "  # no leading combinator => implicit descendant
            ch = self.peek()
            if ch in ">+~":
                comb = ch
                self.i += 1
                self.skip_ws_comments()
            if self.peek() == "|":
                # The column combinator (||) has no meaning on this tree.
                raise SelectorError(UNSUPPORTED)
            if self.peek() in (None, ",", ")"):
                raise SelectorError(SYNTAX)
            sel = self.parse_complex()
            rels.append((comb, sel))
            self.skip_ws_comments()
            ch = self.peek()
            if ch == ",":
                self.i += 1
                continue
            if ch == ")":
                break
            raise SelectorError(SYNTAX)
        if not rels:
            raise SelectorError(SYNTAX)
        return rels

    # -- selector chain ------------------------------------------------------

    def parse_complex(self):
        """Parse one complex selector; stop at ``,`` / ``)`` without eating."""
        first = self.parse_compound()
        steps = [first]
        while True:
            self.skip_ws_comments()
            ch = self.peek()
            if ch is None or ch == "," or ch == ")":
                break
            if ch == "|":
                if self.peek(1) == "|":
                    raise SelectorError(UNSUPPORTED)  # column combinator
                raise SelectorError(SYNTAX)
            if ch in ">+~":
                comb = ch
                self.i += 1
                self.skip_ws_comments()
                if self.peek() in (None, ",", ")"):
                    raise SelectorError(SYNTAX)  # dangling combinator
                nxt = self.parse_compound()
                nxt.comb = comb
                steps.append(nxt)
                continue
            # Whitespace separated two compounds => descendant combinator.
            nxt = self.parse_compound()
            nxt.comb = " "
            steps.append(nxt)
        return steps

    def parse_compound(self):
        simples = []
        while True:
            self.skip_comments_inline()
            ch = self.peek()
            if ch is None:
                break
            if ch in WHITESPACE or ch in ">+~,)]":
                break
            if ch == "|":
                # Namespace-prefixed type selectors are outside the
                # namespace-free light DOM contract.
                raise SelectorError(SYNTAX)
            simple = self.parse_simple()
            if simple[0] == "tag" and simples:
                # A compound has at most one type/universal selector and it
                # must lead the compound (e.g. "a/**/b" is two adjacent
                # type tokens, not a valid compound).
                raise SelectorError(SYNTAX)
            simples.append(simple)
        if not simples:
            raise SelectorError(SYNTAX)
        return Compound(simples)

    def parse_simple(self):
        ch = self.peek()
        if ch == "*":
            self.i += 1
            return ("tag", "*")
        if ch == "#":
            self.i += 1
            return ("id", self.read_ident_required())
        if ch == ".":
            self.i += 1
            return ("class", self.read_ident_required())
        if ch == "[":
            return self.parse_attribute()
        if ch == ":":
            return self.parse_pseudo()
        if ident_start_at(self.s, self.i):
            name, self.i = read_ident(self.s, self.i)
            return ("tag", name)
        raise SelectorError(SYNTAX)

    # -- attribute selectors -------------------------------------------------

    def parse_attribute(self):
        self.i += 1  # '['
        self.skip_ws_comments()
        name = self.read_ident_required()
        self.skip_ws_comments()

        op = None
        ch = self.peek()
        if ch == "=":
            op = "="
            self.i += 1
        elif ch in "~|^$*":
            marker = ch
            self.i += 1
            if self.peek() != "=":
                raise SelectorError(SYNTAX)  # e.g. lone '~' or '|'
            self.i += 1
            op = marker + "="
        elif ch == "]":
            self.i += 1
            return ("attr", name, None, None, None)
        else:
            raise SelectorError(SYNTAX)

        self.skip_ws_comments()
        if self.peek() in ("'", '"'):
            value, self.i = read_string(self.s, self.i)
        else:
            value = self.read_ident_required()
        self.skip_ws_comments()

        flag = None
        if ident_start_at(self.s, self.i):
            flag_name = self.read_ident_required().lower()
            if flag_name not in ("i", "s"):
                raise SelectorError(SYNTAX)
            flag = flag_name
            self.skip_ws_comments()

        if self.peek() != "]":
            raise SelectorError(SYNTAX)
        self.i += 1
        return ("attr", name, op, value, flag)

    # -- pseudo-classes ------------------------------------------------------

    def parse_pseudo(self):
        self.i += 1  # ':'
        if self.peek() == ":":
            # Pseudo-elements (::before, ::part, ...) are unsupported.
            self.i += 1
            if not ident_start_at(self.s, self.i):
                raise SelectorError(SYNTAX)
            self.read_ident_required()
            raise SelectorError(UNSUPPORTED)

        name = self.read_ident_required().lower()

        if self.peek() != "(":
            if name in PLAIN_PSEUDOS:
                return ("pseudo", name, None)
            if name in FUNCTIONAL_PSEUDOS:
                raise SelectorError(SYNTAX)  # missing argument
            raise SelectorError(UNSUPPORTED)

        self.i += 1  # '('
        self.skip_ws_comments()

        if name in LIST_PSEUDOS:
            branches = self.parse_complex_list()
            self.expect_rparen()
            return ("pseudo", name, ("list", branches))

        if name == "has":
            if self.has_depth > 0:
                raise SelectorError(NESTED_HAS)
            self.has_depth += 1
            try:
                rels = self.parse_relative_list()
            finally:
                self.has_depth -= 1
            self.expect_rparen()
            return ("pseudo", "has", ("rels", rels))

        if name in NTH_PSEUDOS:
            nth = self.parse_nth_argument()
            self.expect_rparen()
            return ("pseudo", name, ("nth", nth))

        # Unknown functional pseudo-class (e.g. :unknown(...), :lang(...)).
        raise SelectorError(UNSUPPORTED)

    # -- An+B and the optional 'of S' clause ---------------------------------

    def parse_nth_argument(self):
        a, b = self.read_an_plus_b()
        self.skip_ws_comments()

        of_list = None
        if self.peek() == ")":
            return (a, b, None)
        if ident_start_at(self.s, self.i):
            word, ni = read_ident(self.s, self.i)
            if word.lower() == "of":
                self.i = ni
                self.skip_ws_comments()
                of_list = self.parse_complex_list()
                return (a, b, of_list)
        raise SelectorError(BAD_NTH)

    def read_an_plus_b(self):
        s = self.s
        n = len(s)

        def skip_spaces(j):
            while j < n and s[j] in WHITESPACE:
                j += 1
            return j

        j = skip_spaces(self.i)

        # Keyword forms odd / even (case-insensitive, whole token).
        if j < n and _is_ascii_alpha(s[j]):
            word_start = j
            while j < n and (_is_ascii_alpha(s[j]) or "0" <= s[j] <= "9"):
                j += 1
            word = s[word_start:j].lower()
            boundary = j >= n or s[j] in WHITESPACE or s[j] == ")"
            if word in ("odd", "even") and boundary:
                self.i = j
                return (2, 1 if word == "odd" else 0)
            if word == "n":
                # Plain "n" (possibly signed handled below; bare n here).
                self.i = j
                return self._read_n_offset(j, 1, None)
            raise SelectorError(BAD_NTH)

        sign = 1
        if j < n and s[j] in "+-":
            if s[j] == "-":
                sign = -1
            j += 1
            j = skip_spaces(j)

        digits_start = j
        while j < n and "0" <= s[j] <= "9":
            j += 1
        has_digits = j > digits_start

        if j < n and s[j] in "nN":
            n_pos = j
            j += 1
            if has_digits:
                a = sign * int(s[digits_start:n_pos])
            else:
                a = sign
            return self._read_n_offset(j, a, None)

        if has_digits:
            self.i = j
            return (0, sign * int(s[digits_start:j]))

        raise SelectorError(BAD_NTH)

    def _read_n_offset(self, j, a, _unused):
        """Parse the optional signed B offset after the coefficient ``n``."""
        s = self.s
        n = len(s)

        def skip_spaces(k):
            while k < n and s[k] in WHITESPACE:
                k += 1
            return k

        j = skip_spaces(j)
        b = 0
        if j < n and s[j] in "+-":
            bsign = 1 if s[j] == "+" else -1
            j += 1
            j = skip_spaces(j)
            digits_start = j
            while j < n and "0" <= s[j] <= "9":
                j += 1
            if j == digits_start:
                raise SelectorError(BAD_NTH)  # dangling sign
            b = bsign * int(s[digits_start:j])
        self.i = j
        return (a, b)


def parse_query(query):
    """Parse one selector string into a list of :class:`Compound`."""
    if not isinstance(query, str):
        raise SelectorError(SYNTAX)
    return Parser(query).parse_query()


# ---------------------------------------------------------------------------
# Specificity (Selectors Level 4 specificity rules)
#
# Tuple order is (A=IDs, B=classes/attributes/pseudo-classes,
# C=types/pseudo-elements).  :where() is always zero; :is()/:not()/:has()
# take the max specificity of their arguments; :nth-*(... of S) adds the
# pseudo-class's own (0,1,0) to the max specificity of the of-list.
# ---------------------------------------------------------------------------

def spec_add(x, y):
    return (x[0] + y[0], x[1] + y[1], x[2] + y[2])


def selector_specificity(steps):
    total = (0, 0, 0)
    for compound in steps:
        for simple in compound.simples:
            total = spec_add(total, simple_specificity(simple))
    return total


def simple_specificity(simple):
    kind = simple[0]
    if kind == "tag":
        return (0, 0, 0) if simple[1] == "*" else (0, 0, 1)
    if kind == "id":
        return (1, 0, 0)
    if kind in ("class", "attr"):
        return (0, 1, 0)
    if kind == "pseudo":
        name = simple[1]
        payload = simple[2]
        if name == "where":
            return (0, 0, 0)
        if name in ("is", "not"):
            branches = payload[1]
            return max((selector_specificity(b) for b in branches),
                       default=(0, 0, 0))
        if name == "has":
            rels = payload[1]
            return max((selector_specificity(sel) for _comb, sel in rels),
                       default=(0, 0, 0))
        if name in NTH_PSEUDOS:
            _a, _b, of_list = payload[1]
            weight = (0, 1, 0)
            if of_list:
                weight = spec_add(
                    weight,
                    max((selector_specificity(b) for b in of_list),
                        default=(0, 0, 0)),
                )
            return weight
        # Plain structural pseudo-classes each count as one class.
        return (0, 1, 0)
    return (0, 0, 0)


# ---------------------------------------------------------------------------
# Lightweight document tree
# ---------------------------------------------------------------------------

class Node:
    """An element node with links needed by combinator and position matching."""

    __slots__ = (
        "tag", "id", "classes", "attrs", "parent",
        "elem_children", "child_count", "index",
    )

    def __init__(self, raw, parent):
        if not isinstance(raw, dict):
            raise ValueError("element must be an object")
        tag = raw.get("tag")
        node_id = raw.get("id")
        if not isinstance(tag, str) or not tag:
            raise ValueError("element.tag must be a non-empty string")
        if not isinstance(node_id, str) or not node_id:
            raise ValueError("element.id must be a non-empty string")

        classes = raw.get("classes", [])
        if classes is None:
            classes = []
        if not isinstance(classes, list):
            raise ValueError("element.classes must be a list of strings")
        self.classes = [c if isinstance(c, str) else str(c) for c in classes]

        attrs = raw.get("attributes", {})
        if attrs is None:
            attrs = {}
        if not isinstance(attrs, dict) or not all(isinstance(k, str) for k in attrs):
            raise ValueError("element.attributes must be a string map")
        # The contract calls for string values; stringify any scalar so that
        # numeric/boolean attributes still participate in attribute match.
        self.attrs = {
            k: (v if isinstance(v, str) else str(v)) for k, v in attrs.items()
        }

        children = raw.get("children", [])
        if children is None:
            children = []
        if not isinstance(children, list):
            raise ValueError("element.children must be a list")

        self.tag = tag
        self.id = node_id
        self.classes = classes
        self.attrs = attrs
        self.parent = parent
        self.elem_children = []
        self.child_count = len(children)  # elements + text + comments all count
        self.index = -1

        for child in children:
            if isinstance(child, str):
                continue  # text node
            if isinstance(child, dict) and "tag" in child:
                self.elem_children.append(Node(child, self))
            elif isinstance(child, dict) and "text" in child:
                if not isinstance(child["text"], str):
                    raise ValueError('{"text": ...} must hold a string')
            elif isinstance(child, dict) and "comment" in child:
                if not isinstance(child["comment"], str):
                    raise ValueError('{"comment": ...} must hold a string')
            else:
                raise ValueError("unsupported child node")


def build_document(dom):
    """Build the element tree and return ``(root, preorder_elements)``."""
    if not isinstance(dom, dict):
        raise ValueError("fixture.dom must be an object")
    root = Node(dom, None)
    nodes = []

    def walk(node):
        nodes.append(node)
        for idx, child in enumerate(node.elem_children):
            child.index = idx
            walk(child)

    walk(root)
    return root, nodes


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def ascii_lower_value(value, flag):
    return ascii_lower(value) if flag == "i" else value


def effective_attribute(node, name):
    """Attribute lookup with the id/classes fallback from the README.

    Explicit ``attributes`` entries win; otherwise ``id`` supplies ``id``
    and the class list (space joined) supplies ``class``.
    """
    if name in node.attrs:
        return node.attrs[name]
    if name == "id":
        return node.id
    if name == "class":
        return " ".join(node.classes)
    return None


def attribute_matches(node, name, op, value, flag):
    actual = effective_attribute(node, name)
    if actual is None:
        return False
    if op is None:
        return True
    a = ascii_lower_value(actual, flag)
    v = ascii_lower_value(value, flag)
    if op == "=":
        return a == v
    if op == "~=":
        return any(ascii_lower_value(tok, flag) == v for tok in actual.split())
    if op == "|=":
        return a == v or a.startswith(v + "-")
    if op == "^=":
        return a.startswith(v)
    if op == "$=":
        return a.endswith(v)
    if op == "*=":
        return v in a
    raise SelectorError(SYNTAX)  # pragma: no cover - parser guards ops


def nth_formula_matches(a, b, position):
    """Match a 1-based sibling ``position`` against ``An+B``."""
    if a == 0:
        return position == b
    diff = position - b
    if diff % a != 0:
        return False
    return diff // a >= 0


def previous_element_sibling(node):
    parent = node.parent
    if parent is None or node.index <= 0:
        return None
    return parent.elem_children[node.index - 1]


def same_tag_siblings(node):
    parent = node.parent
    if parent is None:
        return []
    return [sib for sib in parent.elem_children if sib.tag == node.tag]


def match_compound(compound, node, ctx):
    for simple in compound.simples:
        if not match_simple(simple, node, ctx):
            return False
    return True


def match_simple(simple, node, ctx):
    kind = simple[0]

    if kind == "tag":
        return simple[1] == "*" or node.tag == simple[1]

    if kind == "id":
        return node.id == simple[1]

    if kind == "class":
        return simple[1] in node.classes

    if kind == "attr":
        _k, name, op, value, flag = simple
        return attribute_matches(node, name, op, value, flag)

    if kind != "pseudo":  # pragma: no cover - exhaustive AST
        return False

    name = simple[1]
    payload = simple[2]

    if name == "root":
        return node.parent is None

    if name == "empty":
        return node.child_count == 0

    if name == "first-child":
        return node.parent is not None and node.index == 0

    if name == "last-child":
        return (
            node.parent is not None
            and node.index == len(node.parent.elem_children) - 1
        )

    if name == "only-child":
        return node.parent is not None and len(node.parent.elem_children) == 1

    if name == "first-of-type":
        siblings = same_tag_siblings(node)
        return bool(siblings) and siblings[0] is node

    if name == "last-of-type":
        siblings = same_tag_siblings(node)
        return bool(siblings) and siblings[-1] is node

    if name == "only-of-type":
        return len(same_tag_siblings(node)) == 1

    if name in ("is", "where"):
        branches = payload[1]
        return any(match_chain(branch, node, ctx) for branch in branches)

    if name == "not":
        branches = payload[1]
        return not any(match_chain(branch, node, ctx) for branch in branches)

    if name == "has":
        return eval_has(payload[1], node, ctx)

    if name in NTH_PSEUDOS:
        return match_nth(name, payload[1], node, ctx)

    # Unknown pseudo names are rejected at parse time.
    raise SelectorError(UNSUPPORTED)  # pragma: no cover


def match_nth(name, nth, node, ctx):
    a, b, of_list = nth
    parent = node.parent

    if name in ("nth-child", "nth-last-child"):
        if parent is None:
            return False
        siblings = list(parent.elem_children)
        if of_list:
            siblings = [
                sib
                for sib in siblings
                if any(match_chain(branch, sib, ctx) for branch in of_list)
            ]
        try:
            pos = siblings.index(node) + 1
        except ValueError:
            return False  # node does not satisfy the of-list filter
        if name == "nth-last-child":
            pos = len(siblings) - pos + 1
        return nth_formula_matches(a, b, pos)

    # nth-of-type family: position among same-tag element siblings.
    siblings = same_tag_siblings(node)
    if of_list:
        siblings = [
            sib
            for sib in siblings
            if any(match_chain(branch, sib, ctx) for branch in of_list)
        ]
    try:
        pos = siblings.index(node) + 1
    except ValueError:
        return False
    if name == "nth-last-of-type":
        pos = len(siblings) - pos + 1
    return nth_formula_matches(a, b, pos)


def find_predecessor(combinator, right, compound, ctx):
    """Find the node matching ``compound`` on the left of ``combinator``."""
    if combinator == " ":
        cur = right.parent
        while cur is not None:
            if match_compound(compound, cur, ctx):
                return cur
            cur = cur.parent
        return None

    if combinator == ">":
        parent = right.parent
        if parent is not None and match_compound(compound, parent, ctx):
            return parent
        return None

    if combinator == "+":
        prev = previous_element_sibling(right)
        if prev is not None and match_compound(compound, prev, ctx):
            return prev
        return None

    if combinator == "~":
        cur = previous_element_sibling(right)
        while cur is not None:
            if match_compound(compound, cur, ctx):
                return cur
            cur = previous_element_sibling(cur)
        return None

    raise SelectorError(UNSUPPORTED)  # pragma: no cover


def match_chain(steps, subject, ctx):
    """Match a full complex selector chain against ``subject``."""
    if not steps:
        return False
    if not match_compound(steps[-1], subject, ctx):
        return False
    cur = subject
    for i in range(len(steps) - 2, -1, -1):
        combinator = steps[i + 1].comb
        cur = find_predecessor(combinator, cur, steps[i], ctx)
        if cur is None:
            return False
    return True


def relation_holds(combinator, left, right):
    """Check ``left <combinator> right`` for a :has() relative entry."""
    if combinator == ">":
        return right.parent is left
    if combinator == "+":
        return previous_element_sibling(right) is left
    if combinator == "~":
        cur = previous_element_sibling(right)
        while cur is not None:
            if cur is left:
                return True
            cur = previous_element_sibling(cur)
        return False
    if combinator == " ":
        cur = right.parent
        while cur is not None:
            if cur is left:
                return True
            cur = cur.parent
        return False
    return False  # pragma: no cover


def match_relative_chain(lead_combinator, steps, candidate, anchor, ctx):
    """Match a :has() relative selector with ``anchor`` as its left context."""
    if not match_compound(steps[-1], candidate, ctx):
        return False
    cur = candidate
    for i in range(len(steps) - 2, -1, -1):
        cur = find_predecessor(steps[i + 1].comb, cur, steps[i], ctx)
        if cur is None:
            return False
    # ``cur`` is the node matched by the first compound of the relative chain;
    # the leading combinator ties it to the :has() anchor.
    return relation_holds(lead_combinator, anchor, cur)


def eval_has(rels, anchor, ctx):
    for lead_combinator, steps in rels:
        for candidate in ctx["nodes"]:
            if match_relative_chain(lead_combinator, steps, candidate, anchor, ctx):
                return True
    return False


# ---------------------------------------------------------------------------
# Public evaluation
# ---------------------------------------------------------------------------

def evaluate(fixture):
    """Evaluate every query in ``fixture`` and return the response document."""
    if not isinstance(fixture, dict):
        raise ValueError(BAD_FIXTURE)
    dom = fixture.get("dom")
    queries = fixture.get("selectors")
    if not isinstance(queries, list) or not all(isinstance(q, str) for q in queries):
        raise ValueError(BAD_FIXTURE)

    _root, nodes = build_document(dom)
    ctx = {"nodes": nodes}

    results = []
    for query in queries:
        try:
            steps = parse_query(query)
            specificity = list(selector_specificity(steps))
            ids = [
                node.id
                for node in nodes
                if match_chain(steps, node, ctx)
            ]
        except SelectorError as exc:
            results.append({"selector": query, "error": exc.code})
            continue
        results.append(
            {
                "selector": query,
                "ids": ids,
                "specificity": specificity,
            }
        )
    return {"results": results}


# ---------------------------------------------------------------------------
# Legacy helpers kept for backward compatibility with the initial snapshot's
# internal API (the CLI and tests only rely on :func:`evaluate`).
# ---------------------------------------------------------------------------

import re  # noqa: E402

_WORD = r"[A-Za-z_][\w-]*"
_SIMPLE = re.compile(
    rf"([#.])({_WORD})|\[({_WORD})(?:=(\"[^\"]*\"|{_WORD}))?\]"
)


def compounds(query):  # pragma: no cover - legacy helper
    result = []
    weight = [0, 0, 0]
    for part in query.split():
        tests = []
        start = 0
        tag = re.match(rf"\*|{_WORD}", part)
        if tag:
            start = tag.end()
            if tag[0] != "*":
                weight[2] += 1
                tests.append(("tag", tag[0], None))
        while start < len(part):
            match = _SIMPLE.match(part, start)
            if match is None:
                raise ValueError("UNSUPPORTED")
            marker, name, attr, value = match.groups()
            if marker == "#":
                tests.append(("id", name, None))
                weight[0] += 1
            elif marker == ".":
                tests.append(("class", name, None))
                weight[1] += 1
            else:
                tests.append(
                    ("attr", attr, value.strip('"') if value is not None else None)
                )
                weight[1] += 1
            start = match.end()
        result.append(tests)
    if not result:
        raise ValueError("SYNTAX")
    return result, weight


def flatten(raw, parent=None):  # pragma: no cover - legacy helper
    node = dict(raw, parent=parent)
    yield node
    for child in raw.get("children", []):
        if isinstance(child, dict) and "tag" in child:
            yield from flatten(child, node)


def accepts(node, tests):  # pragma: no cover - legacy helper
    for kind, name, value in tests:
        if kind == "tag" and node["tag"] != name:
            return False
        if kind == "id" and node["id"] != name:
            return False
        if kind == "class" and name not in node.get("classes", []):
            return False
        if kind == "attr":
            actual = node.get("attributes", {}).get(name)
            if actual is None or (value is not None and actual != value):
                return False
    return True


def matches(node, parts):  # pragma: no cover - legacy helper
    if not accepts(node, parts[-1]):
        return False
    for tests in reversed(parts[:-1]):
        node = node["parent"]
        while node is not None and not accepts(node, tests):
            node = node["parent"]
        if node is None:
            return False
    return True

