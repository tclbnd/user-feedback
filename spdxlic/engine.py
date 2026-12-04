"""SPDX License Expression v2.3 engine.

Strict lexer and recursive-descent parser, AST flattening / deduplication /
minimal-parenthesis canonicalization, and a compliance satisfiability solver
that understands ``WITH`` exception exemptions and minimum-cardinality
license selection.

Operator precedence (highest first): ``+`` > ``WITH`` > ``AND`` > ``OR``.

Error codes reported through the public API:

* ``SYNTAX_ERROR``      -- malformed expression (bad token, bad placement ...)
* ``UNKNOWN_LICENSE``   -- standard license id absent from ``known_licenses``
* ``UNKNOWN_EXCEPTION`` -- exception id absent from ``known_exceptions``
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Set, Tuple

DEFAULT_LICENSES = [
    "MIT", "Apache-2.0", "BSD-3-Clause", "GPL-2.0-only",
    "GPL-3.0-only", "LGPL-2.1-or-later", "ISC", "MPL-2.0",
]
DEFAULT_EXCEPTIONS = [
    "Classpath-exception-2.0", "LLVM-exception", "GCC-exception-3.1",
]

SYNTAX_ERROR = "SYNTAX_ERROR"
UNKNOWN_LICENSE = "UNKNOWN_LICENSE"
UNKNOWN_EXCEPTION = "UNKNOWN_EXCEPTION"


class SpdxExpressionError(Exception):
    """Raised for any rejected expression; carries a stable ``code``."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# AST nodes (frozen: value equality / hashing enables structural dedup)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class License:
    """An atomic license: standard id / id+ / LicenseRef (case preserved)."""

    id: str
    plus: bool = False

    def render(self, _in_and=False):
        return self.id + ("+" if self.plus else "")


@dataclass(frozen=True)
class With:
    """``license WITH exception`` -- itself an atomic operand."""

    license: License
    exception: str

    def render(self, _in_and=False):
        return self.license.render() + " WITH " + self.exception


@dataclass(frozen=True)
class And:
    children: Tuple[object, ...]


@dataclass(frozen=True)
class Or:
    children: Tuple[object, ...]


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------

_WORD_CHARS = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:-"
)
_KEYWORDS = {"AND", "OR", "WITH"}


@dataclass(frozen=True)
class Token:
    kind: str          # WORD | AND | OR | WITH | LPAREN | RPAREN | PLUS
    text: str
    pos: int
    attached: bool = False  # True when '+' directly follows a word, no space


class Lexer:
    def __init__(self, text):
        self.text = text
        self.n = len(text)

    def tokenize(self):
        tokens = []
        i = 0
        n = self.n
        while i < n:
            ch = self.text[i]
            if ch.isspace():
                i += 1
                continue
            if ch == "(":
                tokens.append(Token("LPAREN", ch, i))
                i += 1
                continue
            if ch == ")":
                tokens.append(Token("RPAREN", ch, i))
                i += 1
                continue
            if ch == "+":
                # A '+' is only legal glued (no preceding whitespace) to a
                # license-id word; the parser enforces the remaining rules.
                attached = (
                    bool(tokens)
                    and tokens[-1].kind == "WORD"
                    and tokens[-1].pos + len(tokens[-1].text) == i
                )
                if not attached:
                    raise SpdxExpressionError(
                        SYNTAX_ERROR,
                        "operator '+' must directly follow a license id (at pos "
                        + str(i) + ")",
                    )
                tokens.append(Token("PLUS", "+", i, attached=True))
                i += 1
                continue
            if ch in _WORD_CHARS:
                start = i
                while i < n and self.text[i] in _WORD_CHARS:
                    i += 1
                word = self.text[start:i]
                upper = word.upper()
                kind = upper if upper in _KEYWORDS else "WORD"
                tokens.append(Token(kind, word, start))
                continue
            raise SpdxExpressionError(
                SYNTAX_ERROR,
                "illegal character " + repr(ch) + " (at pos " + str(i) + ")",
            )
        return tokens


# ---------------------------------------------------------------------------
# Recursive-descent parser
#
#   expression := or_expr
#   or_expr    := and_expr ( OR and_expr )*
#   and_expr   := operand  ( AND operand )*
#   operand    := '(' expression ')' | with_expr | simple
#   with_expr  := simple WITH exception
#   simple     := id [+] | licenseref      # parenthesized expr forbidden
# ---------------------------------------------------------------------------

_DOCREF_RE = re.compile(
    r"^DocumentRef-[A-Za-z0-9.-]+:LicenseRef-[A-Za-z0-9.-]+$"
)
_LICREF_RE = re.compile(r"^LicenseRef-[A-Za-z0-9.-]+$")


class Parser:
    def __init__(self, tokens, lic_map, exc_map):
        self.tokens = tokens
        self.pos = 0
        self.lic_map = lic_map
        self.exc_map = exc_map

    def _peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _next(self):
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def _error(self, msg, tok=None):
        where = " (at pos " + str(tok.pos) + ")" if tok is not None else ""
        return SpdxExpressionError(SYNTAX_ERROR, msg + where)

    def parse(self):
        if not self.tokens:
            raise SpdxExpressionError(SYNTAX_ERROR, "empty expression")
        node = self._parse_or()
        if self._peek() is not None:
            raise self._error("unexpected trailing token", self._peek())
        return node

    def _parse_or(self):
        children = [self._parse_and()]
        while self._peek() is not None and self._peek().kind == "OR":
            self._next()
            children.append(self._parse_and())
        return children[0] if len(children) == 1 else Or(tuple(children))

    def _parse_and(self):
        children = [self._parse_operand()]
        while self._peek() is not None and self._peek().kind == "AND":
            self._next()
            children.append(self._parse_operand())
        return children[0] if len(children) == 1 else And(tuple(children))

    def _parse_operand(self):
        tok = self._peek()
        if tok is None:
            raise self._error("expected an operand, got end of expression")
        if tok.kind == "LPAREN":
            atom = self._parse_paren()
            nxt = self._peek()
            if nxt is not None and nxt.kind == "WITH":
                raise self._error(
                    "'WITH' requires an atomic license on its left, "
                    "not a parenthesized expression",
                    nxt,
                )
            return atom
        if tok.kind in ("AND", "OR", "WITH", "RPAREN", "PLUS"):
            raise self._error("unexpected token " + repr(tok.text), tok)
        return self._parse_with_or_simple()

    def _parse_paren(self):
        open_tok = self._next()  # '('
        if self._peek() is None or self._peek().kind == "RPAREN":
            raise self._error("empty parentheses", open_tok)
        node = self._parse_or()
        close = self._peek()
        if close is None or close.kind != "RPAREN":
            raise self._error("unmatched '('", open_tok)
        self._next()  # consume ')'
        return node

    def _parse_with_or_simple(self):
        simple = self._parse_simple()
        tok = self._peek()
        if tok is not None and tok.kind == "WITH":
            self._next()
            exc_tok = self._peek()
            if exc_tok is None or exc_tok.kind != "WORD":
                raise self._error(
                    "'WITH' must be followed by an exception id",
                    exc_tok if exc_tok is not None else tok,
                )
            self._next()
            key = exc_tok.text.lower()
            if key not in self.exc_map:
                raise SpdxExpressionError(
                    UNKNOWN_EXCEPTION,
                    "unknown SPDX exception id " + repr(exc_tok.text),
                )
            return With(simple, self.exc_map[key])
        return simple

    def _parse_simple(self):
        tok = self._peek()
        if tok is None or tok.kind != "WORD":
            raise self._error("expected a license id", tok)
        self._next()
        word = tok.text
        if _DOCREF_RE.match(word) or _LICREF_RE.match(word):
            # User refs preserve their original spelling and bypass the
            # known-license catalogue; '+' is never legal on them.
            if self._peek() is not None and self._peek().kind == "PLUS":
                raise self._error("'+' is not allowed on a LicenseRef", self._peek())
            return License(word, False)
        if word.startswith(("LicenseRef-", "DocumentRef-")):
            raise self._error("malformed license reference " + repr(word), tok)
        key = word.lower()
        if key not in self.lic_map:
            raise SpdxExpressionError(
                UNKNOWN_LICENSE, "unknown SPDX license id " + repr(word)
            )
        canonical_id = self.lic_map[key]
        plus = False
        if self._peek() is not None and self._peek().kind == "PLUS":
            self._next()
            plus = True
            if self._peek() is not None and self._peek().kind == "PLUS":
                raise self._error("repeated '+' operator", self._peek())
        return License(canonical_id, plus)


# ---------------------------------------------------------------------------
# Canonicalization
# ---------------------------------------------------------------------------

def _flatten(node, kind):
    out = []
    for child in node.children:
        if isinstance(child, kind):
            out.extend(_flatten(child, kind))
        else:
            out.append(child)
    return out


def normalize_ast(node):
    """Flatten same-op siblings, deduplicate structurally, sort canonically."""
    if isinstance(node, License):
        return node
    if isinstance(node, With):
        return With(normalize_ast(node.license), node.exception)
    if isinstance(node, (And, Or)):
        kind = type(node)
        kids = [normalize_ast(c) for c in _flatten(node, kind)]
        # Structural de-duplication (frozen dataclasses hash/eq by value).
        unique = list({k: None for k in kids}.keys())
        unique.sort(key=lambda n: render(n))
        return kind(tuple(unique))
    raise TypeError("unsupported AST node: " + repr(node))


def render(node, in_and=False):
    """Render with minimal parentheses.

    Parentheses are retained only when an ``OR`` group is a direct child of
    an ``AND``; every other redundant bracket is eliminated.
    """
    if isinstance(node, (License, With)):
        return node.render()
    if isinstance(node, And):
        return " AND ".join(render(c, in_and=True) for c in node.children)
    if isinstance(node, Or):
        body = " OR ".join(render(c) for c in node.children)
        return "(" + body + ")" if in_and else body
    raise TypeError("unsupported AST node: " + repr(node))


# ---------------------------------------------------------------------------
# Compliance solving
# ---------------------------------------------------------------------------

def iter_atoms(node):
    """All distinct atomic leaves (License / With), order of first sight."""
    if isinstance(node, (License, With)):
        return [node]
    out = []
    for child in node.children:
        for atom in iter_atoms(child):
            if atom not in out:
                out.append(atom)
    return out


def _base_string(atom):
    if isinstance(atom, With):
        return atom.license.render()
    return atom.render()


class _Solver:
    """Exact minimum-cardinality satisfying-set solver.

    The monotone AND/OR tree is distributed into DNF terms (each term is a
    frozenset of atoms that jointly satisfies the formula).  Terms containing
    a non-compliant atom are infeasible and dropped immediately; subsumed
    supersets are pruned at every step, which keeps sharing (the same atom
    chosen in several OR branches) visible to the global minimum search.
    """

    def __init__(self, allowed, denied):
        self.allowed = allowed          # None => blacklist mode
        self.denied = denied
        self.status_cache = {}

    def is_compliant(self, atom):
        if atom in self.status_cache:
            return self.status_cache[atom]
        full = render(atom)
        base = _base_string(atom)
        if full in self.denied:
            ok = False
        elif self.allowed is not None and full in self.allowed:
            ok = True                                   # explicit WITH exemption
        elif base in self.denied:
            ok = False
        elif self.allowed is None:
            ok = True                                   # blacklist mode
        else:
            ok = base in self.allowed                   # whitelist mode
        self.status_cache[atom] = ok
        return ok

    @staticmethod
    def _prune(terms):
        """Drop every term that is a strict superset of another term."""
        kept = []
        for i, term in enumerate(terms):
            if any(i != j and other < term for j, other in enumerate(terms)):
                continue
            kept.append(term)
        return kept

    def _terms(self, node):
        if isinstance(node, (License, With)):
            return [frozenset((node,))] if self.is_compliant(node) else []
        if isinstance(node, Or):
            seen = set()
            merged = []
            for child in node.children:
                for term in self._terms(child):
                    if term not in seen:
                        seen.add(term)
                        merged.append(term)
            return self._prune(merged)
        if isinstance(node, And):
            # Cartesian distribution: each child must be satisfied.
            combos = [frozenset()]
            for child in node.children:
                child_terms = self._terms(child)
                if not child_terms:
                    return []  # an infeasible conjunct makes every term fail
                nxt = []
                seen = set()
                for base in combos:
                    for term in child_terms:
                        union = base | term
                        if union not in seen:
                            seen.add(union)
                            nxt.append(union)
                combos = self._prune(nxt)
            return combos
        raise TypeError("unsupported AST node: " + repr(node))

    def solve(self, node):
        """Return the minimum-cardinality satisfying set of atoms, or None."""
        terms = self._terms(node)
        if not terms:
            return None
        best = min(
            terms,
            key=lambda term: (
                len(term),
                sorted(render(a) for a in term),
            ),
        )
        return set(best)


# ---------------------------------------------------------------------------
# Public engine
# ---------------------------------------------------------------------------

class SpdxEngine:
    def __init__(self, known_licenses=None, known_exceptions=None):
        licenses = (
            known_licenses if known_licenses is not None else DEFAULT_LICENSES
        )
        exceptions = (
            known_exceptions
            if known_exceptions is not None
            else DEFAULT_EXCEPTIONS
        )
        self.lic_map = {x.lower(): x for x in licenses}
        self.exc_map = {x.lower(): x for x in exceptions}

    # -- parsing -----------------------------------------------------------

    def parse(self, expr):
        if not isinstance(expr, str):
            raise SpdxExpressionError(SYNTAX_ERROR, "expr must be a string")
        tokens = Lexer(expr).tokenize()
        return Parser(tokens, self.lic_map, self.exc_map).parse()

    # -- normalization -----------------------------------------------------

    def normalize(self, expr):
        try:
            tree = normalize_ast(self.parse(expr))
            canonical = render(tree)
        except SpdxExpressionError as exc:
            return {
                "op": "normalize",
                "ok": False,
                "error_code": exc.code,
                "canonical": None,
            }
        return {
            "op": "normalize",
            "ok": True,
            "error_code": None,
            "canonical": canonical,
        }

    # -- policy helpers ----------------------------------------------------

    def _canonicalize_policy_entry(self, entry):
        """Best-effort canonical spelling of an allowed/denied policy item.

        Standard ids/exceptions are mapped to catalogue casing while
        operators are upper-cased; unknown words and LicenseRefs keep their
        original spelling.  Never raises.
        """
        out = []
        for raw in entry.split():
            upper = raw.upper()
            if upper in _KEYWORDS:
                out.append(upper)
                continue
            plus = raw.endswith("+")
            core = raw[:-1] if plus else raw
            low = core.lower()
            if low in self.lic_map:
                out.append(self.lic_map[low] + ("+" if plus else ""))
            elif low in self.exc_map:
                out.append(self.exc_map[low])
            else:
                out.append(raw)  # LicenseRef / unknown spelling preserved
        return " ".join(out)

    def _policy_set(self, entries):
        if entries is None:
            return set()
        return {
            self._canonicalize_policy_entry(e)
            for e in entries
            if e is not None
        }

    # -- evaluation --------------------------------------------------------

    def evaluate(self, expr, allowed=None, denied=None):
        failure = {
            "op": "evaluate",
            "ok": False,
            "error_code": None,
            "compliant": False,
            "chosen": [],
            "blocking": [],
        }
        try:
            tree = normalize_ast(self.parse(expr))
        except SpdxExpressionError as exc:
            failure["error_code"] = exc.code
            return failure

        denied_set = self._policy_set(denied)
        allowed_set = None if allowed is None else self._policy_set(allowed)

        solver = _Solver(allowed_set, denied_set)
        chosen_nodes = solver.solve(tree)

        if chosen_nodes is None:
            blocking = sorted(
                render(a)
                for a in iter_atoms(tree)
                if not solver.is_compliant(a)
            )
            return {
                "op": "evaluate",
                "ok": True,
                "error_code": None,
                "compliant": False,
                "chosen": [],
                "blocking": blocking,
            }

        chosen = sorted({render(a) for a in chosen_nodes})
        return {
            "op": "evaluate",
            "ok": True,
            "error_code": None,
            "compliant": True,
            "chosen": chosen,
            "blocking": [],
        }


def run_scenario(operations, known_licenses=None, known_exceptions=None):
    eng = SpdxEngine(known_licenses, known_exceptions)
    out = []
    for item in operations:
        op = item["op"]
        if op == "normalize":
            out.append(eng.normalize(item["expr"]))
        elif op == "evaluate":
            out.append(
                eng.evaluate(item["expr"], item.get("allowed"), item.get("denied"))
            )
        else:
            raise ValueError("unsupported op: " + str(op))
    return out
