"""Offline SPARQL 1.1 SELECT evaluator for archive snapshots.

The implementation is a small recursive-descent parser plus a bag-oriented
relational algebra evaluator.  Solution mappings are plain dictionaries from
variable names to JSON-like RDF term dictionaries.  Duplicate solutions are
preserved until SELECT DISTINCT projects and deduplicates them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
from functools import cmp_to_key
from urllib.parse import quote, urljoin

XSD_NS = "http://www.w3.org/2001/XMLSchema#"
RDF_LANG_STRING = "http://www.w3.org/1999/02/22-rdf-syntax-ns#langString"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"


class QueryError(ValueError):
    """A query or fixture error whose stable code is reported by the CLI."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class ExprError(Exception):
    """A runtime expression evaluation/type error."""


# ---------------------------------------------------------------------------
# Terms and small value helpers
# ---------------------------------------------------------------------------


def term_key(term):
    """Canonical equality key for RDF terms (language tags are case folded)."""
    if not isinstance(term, dict):
        return repr(term)
    kind = term.get("type")
    value = term.get("value", "")
    if kind == "literal":
        lang = term.get("xml:lang") or term.get("lang") or ""
        return ("L", value, term.get("datatype") or "", str(lang).lower())
    return (kind, value)


def same_term(left, right):
    return term_key(left) == term_key(right)


def normalize_term(term):
    """Return an output-safe copy, folding language tags to lower case."""
    if not isinstance(term, dict):
        return term
    result = {"type": term.get("type"), "value": term.get("value")}
    if term.get("datatype") is not None:
        result["datatype"] = term["datatype"]
    lang = term.get("xml:lang") or term.get("lang")
    if lang:
        result["xml:lang"] = str(lang).lower()
    return result


def output_term(term):
    return normalize_term(term)


def make_literal(value, datatype=None, lang=None):
    result = {"type": "literal", "value": str(value)}
    if datatype:
        result["datatype"] = datatype
    if lang:
        result["xml:lang"] = str(lang).lower()
    return result


def boolean_term(value):
    return make_literal("true" if value else "false", XSD_NS + "boolean")


def integer_term(value):
    return make_literal(str(int(value)), XSD_NS + "integer")


def number_term_from_lexical(lexeme):
    """Create the SPARQL typed literal represented by a numeric token."""
    body = lexeme.lstrip("+-")
    if "e" in body.lower():
        datatype = XSD_NS + "double"
    elif "." in body:
        datatype = XSD_NS + "decimal"
    else:
        datatype = XSD_NS + "integer"
    return make_literal(lexeme, datatype)


INTEGER_DATATYPES = {
    XSD_NS + name
    for name in (
        "integer", "long", "int", "short", "byte", "nonNegativeInteger",
        "positiveInteger", "nonPositiveInteger", "negativeInteger",
        "unsignedLong", "unsignedInt", "unsignedShort", "unsignedByte",
    )
}
NUMERIC_DATATYPES = INTEGER_DATATYPES | {
    XSD_NS + "decimal", XSD_NS + "double", XSD_NS + "float",
}


def numeric_value(term):
    """Return ``(Decimal value, kind)`` for a numeric literal or raise."""
    if not isinstance(term, dict) or term.get("type") != "literal":
        raise ExprError("not numeric")
    datatype = term.get("datatype") or ""
    lexeme = term.get("value", "")
    plain_integer = not datatype and re.fullmatch(r"[+-]?\d+", lexeme or "")
    if datatype in NUMERIC_DATATYPES or plain_integer:
        try:
            value = Decimal(lexeme)
        except (InvalidOperation, ValueError):
            raise ExprError("bad numeric literal")
        if datatype in INTEGER_DATATYPES or plain_integer:
            kind = "integer"
        elif datatype in (XSD_NS + "double", XSD_NS + "float"):
            kind = "double"
        else:
            kind = "decimal"
        return value, kind
    raise ExprError("not numeric")


def numeric_literal(value, kind):
    if kind == "integer":
        return integer_term(value.to_integral_value())
    if kind == "double":
        return make_literal(format(value, "g"), XSD_NS + "double")
    return make_literal(format(value, "f"), XSD_NS + "decimal")


def boolean_value(term):
    if isinstance(term, dict) and term.get("type") == "literal":
        if term.get("datatype") == XSD_NS + "boolean":
            return term.get("value") == "true"
    return None


def effective_boolean(term):
    """SPARQL effective boolean value.  Raise ExprError for invalid values."""
    if not isinstance(term, dict) or term.get("type") != "literal":
        raise ExprError("EBV requires a literal")
    value = term.get("value", "")
    datatype = term.get("datatype") or ""
    if datatype == XSD_NS + "boolean":
        return value == "true"
    if datatype in NUMERIC_DATATYPES:
        number, _ = numeric_value(term)
        return number != 0 and not number.is_nan()
    if not datatype or datatype == XSD_NS + "string" or datatype == RDF_LANG_STRING:
        return len(value) > 0
    raise ExprError("cannot coerce term to boolean")


def terms_equal(left, right):
    if same_term(left, right):
        return True
    try:
        left_number, _ = numeric_value(left)
        right_number, _ = numeric_value(right)
        return left_number == right_number
    except ExprError:
        pass
    left_bool = boolean_value(left)
    right_bool = boolean_value(right)
    if left_bool is not None and right_bool is not None:
        return left_bool == right_bool
    string_like = lambda term: (
        isinstance(term, dict) and term.get("type") == "literal"
        and (
            term.get("datatype") in (None, XSD_NS + "string", RDF_LANG_STRING)
            or term.get("xml:lang")
        )
    )
    if string_like(left) and string_like(right):
        return left.get("value", "") == right.get("value", "")
    return False


def compare_order(left, right):
    """Compare using SPARQL ordering-compatible value rules."""
    try:
        ln, _ = numeric_value(left)
        rn, _ = numeric_value(right)
        return (ln > rn) - (ln < rn)
    except ExprError:
        pass
    lb = boolean_value(left)
    rb = boolean_value(right)
    if lb is not None and rb is not None:
        return (lb > rb) - (lb < rb)
    if isinstance(left, dict) and isinstance(right, dict):
        if left.get("type") == "literal" and right.get("type") == "literal":
            lv = left.get("value", "")
            rv = right.get("value", "")
            return (lv > rv) - (lv < rv)
        if left.get("type") == right.get("type") and left.get("type") in ("uri", "bnode"):
            lv = left.get("value", "")
            rv = right.get("value", "")
            return (lv > rv) - (lv < rv)
    raise ExprError("terms are not order comparable")


def sort_rank(term):
    """Deterministic rank for ORDER BY values and runtime errors."""
    if not isinstance(term, dict):
        return (9, 0.0, str(term))
    kind = term.get("type")
    if kind == "literal":
        try:
            number, _ = numeric_value(term)
            return (0, float(number), term.get("value", ""))
        except ExprError:
            pass
        flag = boolean_value(term)
        if flag is not None:
            return (1, 0.0 if not flag else 1.0, "")
        return (2, 0.0, term.get("value", ""))
    if kind == "uri":
        return (3, 0.0, term.get("value", ""))
    if kind == "bnode":
        return (4, 0.0, term.get("value", ""))
    return (9, 0.0, str(term))


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Token:
    kind: str
    value: str
    pos: int = 0


TOKEN_RE = re.compile(
    r"""
    (?P<WS>[ \t\r\n]+)
  | (?P<COMMENT>\#[^\r\n]*)
  | (?P<STRING>\"\"\"(?:\\.|[^\\])*?\"\"\"
             | '''(?:\\.|[^\\])*?'''
             | "(?:\\.|[^"\\\r\n])*"
             | '(?:\\.|[^'\\\r\n])*')
  | (?P<LANG>@[A-Za-z](?:-[A-Za-z0-9]+)*)
  | (?P<IRI><[^>\r\n]*>)
  | (?P<VAR>\?[A-Za-z_][\w]*)
  | (?P<PNAME>(?:[A-Za-z_][\w.-]*)?:(?:[A-Za-z_][\w.-]*)?)
  | (?P<NUMBER>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)
  | (?P<OP>\^\^|!=|<=|>=|&&|\|\||[(){}\[\];,.:?=<>+\-*/!^])
  | (?P<ID>[A-Za-z_][\w]*)
  | (?P<ANY>.)
    """,
    re.VERBOSE | re.UNICODE,
)


def decode_string(raw):
    if raw.startswith(('"""', "'''")):
        body = raw[3:-3]
    else:
        body = raw[1:-1]
    escapes = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f",
               '"': '"', "'": "'", "\\": "\\"}
    out = []
    i = 0
    while i < len(body):
        char = body[i]
        if char != "\\" or i + 1 >= len(body):
            out.append(char)
            i += 1
            continue
        i += 1
        escaped = body[i]
        if escaped in escapes:
            out.append(escapes[escaped])
            i += 1
        elif escaped == "u" and i + 4 < len(body):
            out.append(chr(int(body[i + 1:i + 5], 16)))
            i += 5
        elif escaped == "U" and i + 8 < len(body):
            out.append(chr(int(body[i + 1:i + 9], 16)))
            i += 9
        else:
            out.append(escaped)
            i += 1
    return "".join(out)


def tokenize(query):
    if not isinstance(query, str):
        raise QueryError("SYNTAX")
    tokens = []
    pos = 0
    while pos < len(query):
        match = TOKEN_RE.match(query, pos)
        if not match:
            raise QueryError("SYNTAX")
        kind = match.lastgroup
        lexeme = match.group()
        if kind in ("WS", "COMMENT"):
            pos = match.end()
            continue
        if kind == "STRING":
            lexeme = decode_string(lexeme)
        elif kind == "IRI":
            lexeme = lexeme[1:-1]
        tokens.append(Token(kind, lexeme, pos))
        pos = match.end()
    tokens.append(Token("EOF", "", len(query)))
    return tokens


# ---------------------------------------------------------------------------
# AST nodes
# ---------------------------------------------------------------------------


@dataclass
class Var:
    name: str


@dataclass
class Const:
    term: dict


@dataclass
class TriplePat:
    subject: object
    predicate: object
    object: object


@dataclass
class GroupPat:
    items: list


@dataclass
class FilterPat:
    expr: object


@dataclass
class BindPat:
    variable: str
    expr: object


@dataclass
class OptionalPat:
    pattern: object


@dataclass
class MinusPat:
    pattern: object


@dataclass
class UnionPat:
    left: object
    right: object


@dataclass
class UnaryExpr:
    operator: str
    expr: object


@dataclass
class BinaryExpr:
    operator: str
    left: object
    right: object


@dataclass
class FunctionExpr:
    name: str
    args: list
    distinct: bool = False


@dataclass
class AggregateExpr:
    name: str
    distinct: bool
    argument: object | None


@dataclass
class ExistsExpr:
    negated: bool
    pattern: object


@dataclass
class ProjectionItem:
    expr: object
    alias: str


@dataclass
class Projection:
    items: list
    star: bool = False
    distinct: bool = False


@dataclass
class OrderKey:
    expr: object
    descending: bool = False


@dataclass
class Query:
    projection: Projection
    pattern: GroupPat
    group_by: list
    having: list
    order_by: list
    limit: int | None
    offset: int


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


class Parser:
    def __init__(self, query):
        self.tokens = tokenize(query)
        self.index = 0
        self.prefixes = {}
        self.base = None
        self.blank_count = 0
        self.extra_triples = []

    @property
    def current(self):
        return self.tokens[min(self.index, len(self.tokens) - 1)]

    def peek(self, offset=1):
        pos = min(self.index + offset, len(self.tokens) - 1)
        return self.tokens[pos]

    def advance(self):
        token = self.current
        if self.index < len(self.tokens) - 1:
            self.index += 1
        return token

    def at_punct(self, value):
        token = self.current
        return token.kind == "OP" and token.value == value

    def at_any_punct(self, values):
        token = self.current
        return token.kind == "OP" and token.value in values

    def at_word(self, *words):
        token = self.current
        return token.kind == "ID" and token.value.upper() in {w.upper() for w in words}

    def expect_word(self, word):
        if not self.at_word(word):
            raise QueryError("SYNTAX")
        return self.advance()

    def expect_punct(self, value):
        if not self.at_punct(value):
            raise QueryError("SYNTAX")
        return self.advance()

    def expect_variable(self):
        token = self.current
        if token.kind != "VAR":
            raise QueryError("SYNTAX")
        self.advance()
        return token.value[1:]

    def resolve_iri(self, value):
        if self.base:
            return urljoin(self.base, value)
        return value

    def prefix_term(self, raw):
        if ":" not in raw:
            raise QueryError("UNDEFINED_PREFIX")
        prefix, local = raw.split(":", 1)
        if prefix == "_":
            if not local:
                raise QueryError("SYNTAX")
            return Const({"type": "bnode", "value": local})
        if prefix not in self.prefixes or not local:
            raise QueryError("UNDEFINED_PREFIX")
        return Const({"type": "uri", "value": self.prefixes[prefix] + local})

    def parse(self):
        while self.at_word("PREFIX", "BASE"):
            if self.at_word("PREFIX"):
                self.advance()
                label = self.current
                if label.kind != "PNAME" or not label.value.endswith(":") or label.value.count(":") != 1:
                    raise QueryError("SYNTAX")
                self.advance()
                iri = self.current
                if iri.kind != "IRI":
                    raise QueryError("SYNTAX")
                self.advance()
                self.prefixes[label.value[:-1]] = self.resolve_iri(iri.value)
            else:
                self.advance()
                iri = self.current
                if iri.kind != "IRI":
                    raise QueryError("SYNTAX")
                self.advance()
                self.base = self.resolve_iri(iri.value)

        self.expect_word("SELECT")
        distinct = False
        if self.at_word("DISTINCT"):
            self.advance()
            distinct = True
        elif self.at_word("REDUCED"):
            self.advance()

        projection = self.parse_projection(distinct)
        if self.at_word("WHERE"):
            self.advance()
        if not self.at_punct("{"):
            raise QueryError("SYNTAX")
        pattern = self.parse_group()

        group_by = []
        having = []
        order_by = []
        limit = None
        offset = 0

        while self.current.kind != "EOF":
            if self.at_word("GROUP"):
                group_by = self.parse_group_by()
            elif self.at_word("HAVING"):
                having = self.parse_having()
            elif self.at_word("ORDER"):
                order_by = self.parse_order_by()
            elif self.at_word("LIMIT"):
                limit = self.parse_integer_clause()
            elif self.at_word("OFFSET"):
                offset = self.parse_integer_clause()
            elif self.at_word("FROM"):
                self.parse_from()
            else:
                raise QueryError("SYNTAX")

        return Query(projection, pattern, group_by, having, order_by, limit, offset)

    def parse_from(self):
        self.advance()  # FROM
        if self.at_word("NAMED"):
            self.advance()
        if self.current.kind in ("IRI", "PNAME"):
            self.advance()

    def parse_integer_clause(self):
        self.advance()
        sign = 1
        if self.at_punct("-"):
            self.advance()
            sign = -1
        token = self.current
        if token.kind != "NUMBER":
            raise QueryError("SYNTAX")
        self.advance()
        try:
            return sign * int(token.value)
        except ValueError:
            raise QueryError("SYNTAX")

    def parse_projection(self, distinct):
        items = []
        star = False
        if self.at_punct("*"):
            self.advance()
            star = True
        else:
            while True:
                token = self.current
                if token.kind == "EOF" or self.at_word("WHERE") or self.at_punct("{"):
                    break
                if token.kind == "VAR":
                    name = self.expect_variable()
                    alias = name
                    if self.at_word("AS"):
                        self.advance()
                        alias = self.expect_variable()
                    items.append(ProjectionItem(Var(name), alias))
                elif self.at_punct("("):
                    self.advance()  # opening projection parenthesis
                    expression = self.parse_expression()
                    self.expect_word("AS")
                    alias = self.expect_variable()
                    self.expect_punct(")")
                    items.append(ProjectionItem(expression, alias))
                else:
                    raise QueryError("SYNTAX")
        if not star and not items:
            raise QueryError("SYNTAX")
        return Projection(items=items, star=star, distinct=distinct)

    def parse_group(self):
        self.expect_punct("{")
        items = []
        while not self.at_punct("}"):
            if self.current.kind == "EOF":
                raise QueryError("SYNTAX")
            if self.at_punct("."):
                # SPARQL permits optional '.' separators between pattern parts.
                self.advance()
                continue
            if self.at_word("FILTER"):
                self.advance()
                items.append(FilterPat(self.parse_expression()))
            elif self.at_word("BIND"):
                self.advance()
                parenthesized = self.at_punct("(")
                if parenthesized:
                    self.advance()
                expression = self.parse_expression()
                self.expect_word("AS")
                variable = self.expect_variable()
                if parenthesized:
                    self.expect_punct(")")
                items.append(BindPat(variable, expression))
            elif self.at_word("OPTIONAL"):
                self.advance()
                items.append(OptionalPat(self.parse_group()))
            elif self.at_word("MINUS"):
                self.advance()
                items.append(MinusPat(self.parse_group()))
            elif self.at_punct("{"):
                node = self.parse_group()
                while self.at_word("UNION"):
                    self.advance()
                    right = self.parse_group()
                    node = UnionPat(node, right)
                items.append(node)
            else:
                items.extend(self.parse_triples())
        self.expect_punct("}")
        return GroupPat(items)

    def parse_triples(self):
        if self.at_punct("["):
            self.advance()
            subject = Const({"type": "bnode", "value": f"__blank_{self.blank_count}"})
            self.blank_count += 1
            triples = []
            if not self.at_punct("]"):
                triples.extend(self.parse_predicate_object_list(subject))
                self.expect_punct("]")
                if self._at_predicate_start():
                    triples.extend(self.parse_predicate_object_list(subject))
            else:
                self.advance()
                triples.extend(self.parse_predicate_object_list(subject))
            if self.at_punct("."):
                self.advance()
            return triples

        subject = self.parse_term_pattern()
        triples = self.parse_predicate_object_list(subject)
        if self.extra_triples:
            triples.extend(self.extra_triples)
            self.extra_triples = []
        if self.at_punct("."):
            self.advance()
        return triples

    def _at_predicate_start(self):
        token = self.current
        return (
            token.kind in ("VAR", "IRI", "PNAME")
            or (token.kind == "ID" and token.value.lower() == "a")
        )

    def parse_predicate_object_list(self, subject):
        triples = []
        while True:
            predicate = self.parse_predicate()
            objects = [self.parse_term_pattern()]
            while self.at_punct(","):
                self.advance()
                objects.append(self.parse_term_pattern())
            for obj in objects:
                triples.append(TriplePat(subject, predicate, obj))

            if self.at_punct(";"):
                self.advance()
                if self.at_any_punct(("}", "]", ".")):
                    break
                continue
            break
        return triples

    def parse_predicate(self):
        token = self.current
        if token.kind == "ID" and token.value.lower() == "a":
            self.advance()
            return Const({"type": "uri", "value": RDF_TYPE})
        return self.parse_term_pattern()

    def parse_term_pattern(self):
        token = self.current
        if token.kind == "VAR":
            self.advance()
            return Var(token.value[1:])
        if token.kind == "IRI":
            self.advance()
            return Const({"type": "uri", "value": self.resolve_iri(token.value)})
        if token.kind == "PNAME":
            self.advance()
            return self.prefix_term(token.value)
        if token.kind == "STRING":
            self.advance()
            term = {"type": "literal", "value": token.value}
            if self.current.kind == "LANG":
                lang = self.advance().value[1:]
                term["xml:lang"] = lang.lower()
            elif self.at_punct("^^"):
                self.advance()
                datatype = self.parse_term_pattern()
                if not isinstance(datatype, Const) or datatype.term.get("type") != "uri":
                    raise QueryError("SYNTAX")
                term["datatype"] = datatype.term["value"]
            return Const(term)
        if token.kind == "NUMBER":
            self.advance()
            return Const(number_term_from_lexical(token.value))
        if token.kind == "ID" and token.value.lower() in ("true", "false"):
            self.advance()
            return Const(boolean_term(token.value.lower() == "true"))
        if self.at_punct("+") or self.at_punct("-"):
            if self.peek().kind == "NUMBER":
                sign = self.advance().value
                number = self.advance().value
                return Const(number_term_from_lexical(sign + number))
        if self.at_punct("["):
            return self.parse_blank_object()
        raise QueryError("SYNTAX")

    def parse_blank_object(self):
        self.expect_punct("[")
        subject = Const({"type": "bnode", "value": f"__blank_{self.blank_count}"})
        self.blank_count += 1
        if not self.at_punct("]"):
            inner = self.parse_predicate_object_list(subject)
            self.extra_triples.extend(inner)
        self.expect_punct("]")
        return subject

    def parse_group_by(self):
        self.expect_word("GROUP")
        self.expect_word("BY")
        keys = []
        while self._at_expression_start() and not self.at_word("HAVING", "ORDER", "LIMIT", "OFFSET"):
            keys.append(self.parse_expression())
        if not keys:
            raise QueryError("SYNTAX")
        return keys

    def parse_having(self):
        self.expect_word("HAVING")
        conditions = []
        while self._at_expression_start() and not self.at_word("ORDER", "LIMIT", "OFFSET"):
            conditions.append(self.parse_expression())
        if not conditions:
            raise QueryError("SYNTAX")
        return conditions

    def parse_order_by(self):
        self.expect_word("ORDER")
        self.expect_word("BY")
        keys = []
        while self.current.kind != "EOF" and not self.at_word(
            "LIMIT", "OFFSET", "GROUP", "HAVING", "FROM"
        ):
            descending = False
            if self.at_word("ASC", "DESC"):
                descending = self.at_word("DESC")
                self.advance()
                if self.at_punct("("):
                    self.advance()
                    expression = self.parse_expression()
                    self.expect_punct(")")
                else:
                    expression = self.parse_expression()
            else:
                expression = self.parse_expression()
                if self.at_word("DESC"):
                    self.advance()
                    descending = True
                elif self.at_word("ASC"):
                    self.advance()
            keys.append(OrderKey(expression, descending))
        if not keys:
            raise QueryError("SYNTAX")
        return keys

    def _at_expression_start(self):
        token = self.current
        if token.kind in ("VAR", "STRING", "IRI", "PNAME", "NUMBER"):
            return True
        if token.kind == "OP" and token.value in ("(", "!", "-", "+"):
            return True
        if token.kind == "ID":
            return True
        return False

    def parse_expression(self, minimum_precedence=0):
        left = self.parse_unary_expression()
        precedence = {"||": 1, "&&": 2, "=": 3, "!=": 3, "IN": 3,
                      "<": 4, ">": 4, "<=": 4, ">=": 4,
                      "+": 5, "-": 5, "*": 6, "/": 6}
        while True:
            token = self.current
            operator = None
            if token.kind == "OP" and token.value in precedence:
                operator = token.value
            elif token.kind == "ID" and token.value.upper() == "IN":
                operator = "IN"
            elif self.at_word("NOT") and self.peek().kind == "ID" and self.peek().value.upper() == "IN":
                operator = "NOT_IN"
            if operator is None or precedence[operator] < minimum_precedence:
                break
            self.advance()
            if operator in ("IN", "NOT_IN"):
                if operator == "NOT_IN":
                    self.advance()  # IN
                self.expect_punct("(")
                arguments = [left]
                if not self.at_punct(")"):
                    arguments.append(self.parse_expression())
                    while self.at_punct(","):
                        self.advance()
                        arguments.append(self.parse_expression())
                self.expect_punct(")")
                left = FunctionExpr("IN" if operator == "IN" else "NOT_IN", arguments)
            else:
                right = self.parse_expression(precedence[operator] + 1)
                left = BinaryExpr(operator, left, right)
        return left

    def parse_unary_expression(self):
        if self.at_punct("!"):
            self.advance()
            return UnaryExpr("!", self.parse_unary_expression())
        if self.at_punct("-"):
            self.advance()
            return UnaryExpr("-", self.parse_unary_expression())
        if self.at_punct("+"):
            self.advance()
            return UnaryExpr("+", self.parse_unary_expression())
        return self.parse_primary_expression()

    def parse_primary_expression(self):
        token = self.current
        if token.kind == "VAR":
            self.advance()
            return Var(token.value[1:])
        if token.kind in ("STRING", "IRI", "PNAME", "NUMBER") or (
            token.kind == "ID" and token.value.lower() in ("true", "false")
        ):
            return self.parse_term_pattern()
        if self.at_punct("("):
            self.advance()
            expression = self.parse_expression()
            self.expect_punct(")")
            return expression
        if self.at_word("EXISTS"):
            self.advance()
            return ExistsExpr(False, self.parse_group())
        if self.at_word("NOT") and self.peek().kind == "ID" and self.peek().value.upper() == "EXISTS":
            self.advance()
            self.advance()  # EXISTS
            return ExistsExpr(True, self.parse_group())
        if token.kind == "ID" and self.peek().kind == "OP" and self.peek().value == "(":
            return self.parse_function_call()
        raise QueryError("SYNTAX")

    def parse_function_call(self):
        name_token = self.advance()
        name = name_token.value.upper()
        self.expect_punct("(")
        distinct = False
        if self.at_word("DISTINCT"):
            self.advance()
            distinct = True
        star_seen = False
        arguments = []
        if self.at_punct("*"):
            self.advance()
            star_seen = True
            if name != "COUNT":
                raise QueryError("SYNTAX")
        elif not self.at_punct(")"):
            arguments.append(self.parse_expression())
            while self.at_punct(","):
                self.advance()
                arguments.append(self.parse_expression())
        self.expect_punct(")")
        if name in ("COUNT", "SUM", "AVG", "MIN", "MAX"):
            argument = None if star_seen else (arguments[0] if arguments else None)
            return AggregateExpr(name, distinct, argument)
        return FunctionExpr(name, arguments, distinct)


def parse_query(query):
    parser = Parser(query)
    return parser.parse()


# ---------------------------------------------------------------------------
# AST traversal and semantic validation
# ---------------------------------------------------------------------------


def expression_children(node):
    if isinstance(node, UnaryExpr):
        return [node.expr]
    if isinstance(node, BinaryExpr):
        return [node.left, node.right]
    if isinstance(node, FunctionExpr):
        return node.args
    if isinstance(node, AggregateExpr) and node.argument is not None:
        return [node.argument]
    if isinstance(node, ExistsExpr):
        return [node.pattern]
    return []


def contains_aggregate(node):
    if isinstance(node, AggregateExpr):
        return True
    return any(contains_aggregate(child) for child in expression_children(node))


def collect_expression_variables(node, acc):
    if isinstance(node, Var):
        if node.name not in acc:
            acc.append(node.name)
    elif isinstance(node, ExistsExpr):
        collect_pattern_variables(node.pattern, acc)
    else:
        for child in expression_children(node):
            collect_expression_variables(child, acc)


def collect_pattern_variables(pattern, acc):
    if isinstance(pattern, Var):
        if pattern.name not in acc:
            acc.append(pattern.name)
    elif isinstance(pattern, TriplePat):
        for slot in (pattern.subject, pattern.predicate, pattern.object):
            collect_pattern_variables(slot, acc)
    elif isinstance(pattern, GroupPat):
        for item in pattern.items:
            collect_pattern_variables(item, acc)
    elif isinstance(pattern, FilterPat):
        collect_expression_variables(pattern.expr, acc)
    elif isinstance(pattern, BindPat):
        if pattern.variable not in acc:
            acc.append(pattern.variable)
        collect_expression_variables(pattern.expr, acc)
    elif isinstance(pattern, (OptionalPat, MinusPat)):
        collect_pattern_variables(pattern.pattern, acc)
    elif isinstance(pattern, UnionPat):
        collect_pattern_variables(pattern.left, acc)
        collect_pattern_variables(pattern.right, acc)


def query_uses_aggregation(query):
    if query.group_by:
        return True
    for item in query.projection.items:
        if contains_aggregate(item.expr):
            return True
    for expression in query.having:
        if contains_aggregate(expression):
            return True
    for key in query.order_by:
        if contains_aggregate(key.expr):
            return True
    return False


def check_ungrouped_expression(expression, grouped_names):
    """Reject non-aggregate variables outside the GROUP BY keys."""
    if isinstance(expression, Var):
        if expression.name not in grouped_names:
            raise QueryError("UNGROUPED_VARIABLE")
        return
    if isinstance(expression, AggregateExpr):
        # Aggregate arguments are evaluated over each group and may mention
        # arbitrary variables from the grouped solution sequence.
        return
    if isinstance(expression, ExistsExpr):
        return
    for child in expression_children(expression):
        check_ungrouped_expression(child, grouped_names)


def check_bind_scopes(pattern):
    if isinstance(pattern, GroupPat):
        bound_here = set()
        for item in pattern.items:
            if isinstance(item, BindPat):
                if item.variable in bound_here:
                    raise QueryError("BIND_REBIND")
                bound_here.add(item.variable)
            check_bind_scopes(item)
    elif isinstance(pattern, (OptionalPat, MinusPat)):
        check_bind_scopes(pattern.pattern)
    elif isinstance(pattern, UnionPat):
        check_bind_scopes(pattern.left)
        check_bind_scopes(pattern.right)


def validate_query(query):
    if not query.projection.star:
        aliases = [item.alias for item in query.projection.items]
        if len(aliases) != len(set(aliases)):
            raise QueryError("BIND_REBIND")
    check_bind_scopes(query.pattern)

    if query.group_by or query_uses_aggregation(query):
        grouped_names = {
            key.name for key in query.group_by if isinstance(key, Var)
        }
        if query.projection.star:
            columns = collect_pattern_variables(query.pattern, [])
            for name in columns:
                if name not in grouped_names:
                    raise QueryError("UNGROUPED_VARIABLE")
            items = [ProjectionItem(Var(name), name) for name in columns]
        else:
            items = query.projection.items
            for item in items:
                check_ungrouped_expression(item.expr, grouped_names)
        for condition in query.having:
            check_ungrouped_expression(condition, grouped_names)
        sortable_names = set(grouped_names) | {item.alias for item in items}
        for key in query.order_by:
            check_ungrouped_expression(key.expr, sortable_names)


# ---------------------------------------------------------------------------
# Evaluation context and engine
# ---------------------------------------------------------------------------


@dataclass
class EvalContext:
    engine: object = None
    group_rows: list | None = None


def compatible(left, right):
    for name, term in right.items():
        if name in left and not same_term(left[name], term):
            return False
    return True


def left_join(left_rows, right_rows):
    result = []
    for left in left_rows:
        matches = [right for right in right_rows if compatible(left, right)]
        if not matches:
            result.append(dict(left))
            continue
        for right in matches:
            merged = dict(left)
            merged.update(right)
            result.append(merged)
    return result


def minus_rows(left_rows, right_rows):
    result = []
    for left in left_rows:
        if not any(compatible(left, right) for right in right_rows):
            result.append(dict(left))
    return result


class Engine:
    def __init__(self, triples):
        self.triples = triples

    # -- graph patterns ----------------------------------------------------

    def eval_pattern(self, node, rows):
        if isinstance(node, GroupPat):
            current = list(rows)
            for item in node.items:
                current = self.eval_pattern(item, current)
            return current
        if isinstance(node, TriplePat):
            return self.eval_triple(node, rows)
        if isinstance(node, FilterPat):
            return [row for row in rows if self.eval_filter(node.expr, row)]
        if isinstance(node, BindPat):
            result = []
            for row in rows:
                new_row = dict(row)
                try:
                    new_row[node.variable] = self.eval_expr(
                        node.expr, row, EvalContext(self)
                    )
                except ExprError:
                    # A failed assignment leaves the target unbound; the
                    # surrounding solution is still retained.
                    pass
                result.append(new_row)
            return result
        if isinstance(node, OptionalPat):
            right = self.eval_pattern(node.pattern, [{}])
            return left_join(rows, right)
        if isinstance(node, MinusPat):
            right = self.eval_pattern(node.pattern, [{}])
            return minus_rows(rows, right)
        if isinstance(node, UnionPat):
            result = []
            # Each alternative is joined to the accumulated left sequence.
            result.extend(self.eval_pattern(node.left, rows))
            result.extend(self.eval_pattern(node.right, rows))
            return result
        raise QueryError("SYNTAX")

    def bind_slot(self, pattern, graph_term, row):
        if isinstance(pattern, Var):
            name = pattern.name
            if name in row:
                if not same_term(row[name], graph_term):
                    return None
                return row
            row[name] = normalize_term(graph_term)
            return row
        if isinstance(pattern, Const):
            if same_term(pattern.term, graph_term):
                return row
            return None
        raise QueryError("SYNTAX")

    def eval_triple(self, triple, rows):
        result = []
        for row in rows:
            for graph_triple in self.triples:
                candidate = dict(row)
                if self.bind_slot(triple.subject, graph_triple[0], candidate) is None:
                    continue
                if self.bind_slot(triple.predicate, graph_triple[1], candidate) is None:
                    continue
                if self.bind_slot(triple.object, graph_triple[2], candidate) is None:
                    continue
                result.append(candidate)
        return result

    def eval_filter(self, expression, row, context=None):
        try:
            value = self.eval_expr(expression, row, context or EvalContext(self))
            return effective_boolean(value)
        except ExprError:
            return False

    def expression_state(self, expression, row, context):
        try:
            return effective_boolean(self.eval_expr(expression, row, context))
        except ExprError:
            return None

    # -- expressions -------------------------------------------------------

    def eval_expr(self, node, row, context=None):
        if context is None:
            context = EvalContext(self)
        if isinstance(node, Var):
            if node.name not in row:
                raise ExprError("unbound variable: " + node.name)
            return row[node.name]
        if isinstance(node, Const):
            return node.term
        if isinstance(node, UnaryExpr):
            return self.eval_unary(node, row, context)
        if isinstance(node, BinaryExpr):
            return self.eval_binary(node, row, context)
        if isinstance(node, FunctionExpr):
            return self.eval_function(node, row, context)
        if isinstance(node, AggregateExpr):
            return self.eval_aggregate(node, row, context)
        if isinstance(node, ExistsExpr):
            inner = self.eval_pattern(node.pattern, [dict(row)])
            found = bool(inner)
            return boolean_term(not found if node.negated else found)
        raise ExprError("unsupported expression")

    def eval_unary(self, node, row, context):
        if node.operator == "!":
            state = self.expression_state(node.expr, row, context)
            if state is None:
                raise ExprError("error in negated expression")
            return boolean_term(not state)
        value = self.eval_expr(node.expr, row, context)
        number, kind = numeric_value(value)
        if node.operator == "-":
            number = -number
        return numeric_literal(number, kind)

    def eval_binary(self, node, row, context):
        op = node.operator
        if op in ("&&", "||"):
            left_state = self.expression_state(node.left, row, context)
            right_state = self.expression_state(node.right, row, context)
            if op == "&&":
                if left_state is False or right_state is False:
                    result = False
                elif left_state is True and right_state is True:
                    result = True
                else:
                    raise ExprError("error in logical conjunction")
            else:
                if left_state is True or right_state is True:
                    result = True
                elif left_state is False and right_state is False:
                    result = False
                else:
                    raise ExprError("error in logical disjunction")
            return boolean_term(result)

        left = self.eval_expr(node.left, row, context)
        right = self.eval_expr(node.right, row, context)

        if op == "=":
            return boolean_term(terms_equal(left, right))
        if op == "!=":
            return boolean_term(not terms_equal(left, right))

        if op in ("<", ">", "<=", ">="):
            comparison = compare_order(left, right)
            if op == "<":
                result = comparison < 0
            elif op == ">":
                result = comparison > 0
            elif op == "<=":
                result = comparison <= 0
            else:
                result = comparison >= 0
            return boolean_term(result)

        if op in ("+", "-", "*", "/"):
            left_number, left_kind = numeric_value(left)
            right_number, right_kind = numeric_value(right)
            try:
                if op == "+":
                    value = left_number + right_number
                elif op == "-":
                    value = left_number - right_number
                elif op == "*":
                    value = left_number * right_number
                else:
                    if right_number == 0:
                        raise ExprError("division by zero")
                    value = left_number / right_number
            except ExprError:
                raise
            except Exception:
                raise ExprError("arithmetic error")
            if op == "/":
                kind = "decimal"
            elif left_kind == "integer" and right_kind == "integer":
                kind = "integer"
            elif left_kind == "double" or right_kind == "double":
                kind = "double"
            else:
                kind = "decimal"
            return numeric_literal(value, kind)

        raise ExprError("unknown operator")

    def lexical(self, term):
        if isinstance(term, dict) and term.get("type") in ("literal", "uri", "bnode"):
            return term.get("value", "")
        raise ExprError("lexical value required")

    def eval_function(self, node, row, context):
        name = node.name
        args = node.args

        if name == "BOUND":
            if len(args) != 1 or not isinstance(args[0], Var):
                raise ExprError("BOUND requires a variable")
            return boolean_term(args[0].name in row)

        if name == "COALESCE":
            for argument in args:
                try:
                    return self.eval_expr(argument, row, context)
                except ExprError:
                    continue
            raise ExprError("COALESCE has no usable argument")

        if name == "IF":
            if len(args) != 3:
                raise ExprError("IF requires three arguments")
            condition = self.expression_state(args[0], row, context)
            if condition is None:
                raise ExprError("IF condition error")
            chosen = args[1] if condition else args[2]
            return self.eval_expr(chosen, row, context)

        if name in ("IN", "NOT_IN"):
            if not args:
                raise ExprError("IN requires arguments")
            target = self.eval_expr(args[0], row, context)
            matched = False
            for candidate_node in args[1:]:
                try:
                    candidate = self.eval_expr(candidate_node, row, context)
                    if terms_equal(target, candidate):
                        matched = True
                        break
                except ExprError:
                    continue
            return boolean_term(matched if name == "IN" else not matched)

        values = [self.eval_expr(argument, row, context) for argument in args]

        if name == "STR":
            if len(values) != 1:
                raise ExprError("STR requires one argument")
            term = values[0]
            if term.get("type") in ("literal", "uri"):
                return make_literal(term.get("value", ""))
            raise ExprError("STR requires a literal or IRI")

        if name == "LANG":
            if len(values) != 1 or values[0].get("type") != "literal":
                raise ExprError("LANG requires a literal")
            return make_literal(values[0].get("xml:lang") or "")

        if name == "DATATYPE":
            if len(values) != 1 or values[0].get("type") != "literal":
                raise ExprError("DATATYPE requires a literal")
            if values[0].get("datatype"):
                datatype = values[0]["datatype"]
            elif values[0].get("xml:lang"):
                datatype = RDF_LANG_STRING
            else:
                datatype = XSD_NS + "string"
            return {"type": "uri", "value": datatype}

        if name == "REGEX":
            if len(values) not in (2, 3):
                raise ExprError("REGEX requires two or three arguments")
            text = self.lexical(values[0])
            pattern = self.lexical(values[1])
            flags = self.lexical(values[2]) if len(values) == 3 else ""
            python_flags = 0
            for flag in flags:
                if flag == "i":
                    python_flags |= re.IGNORECASE
                elif flag == "m":
                    python_flags |= re.MULTILINE
                elif flag == "s":
                    python_flags |= re.DOTALL
                elif flag == "x":
                    python_flags |= re.VERBOSE
                else:
                    raise ExprError("unsupported regex flag")
            try:
                matcher = re.compile(pattern, python_flags)
            except re.error:
                raise ExprError("invalid regular expression")
            return boolean_term(matcher.search(text) is not None)

        if name == "CONCAT":
            return make_literal("".join(self.lexical(value) for value in values))

        if name == "STRLEN":
            return integer_term(len(self.lexical(values[0])))

        if name in ("UCASE", "LCASE"):
            text = self.lexical(values[0])
            return make_literal(text.upper() if name == "UCASE" else text.lower())

        if name == "CONTAINS":
            return boolean_term(self.lexical(values[1]) in self.lexical(values[0]))
        if name == "STARTSWITH":
            return boolean_term(self.lexical(values[0]).startswith(self.lexical(values[1])))
        if name == "ENDSWITH":
            return boolean_term(self.lexical(values[0]).endswith(self.lexical(values[1])))

        if name == "STRBEFORE":
            text = self.lexical(values[0])
            separator = self.lexical(values[1])
            position = text.find(separator)
            return make_literal(text[:position] if position >= 0 else "")
        if name == "STRAFTER":
            text = self.lexical(values[0])
            separator = self.lexical(values[1])
            position = text.find(separator)
            return make_literal(text[position + len(separator):] if position >= 0 else "")

        if name == "SUBSTR":
            text = self.lexical(values[0])
            start, _ = numeric_value(values[1])
            begin = max(0, int(start) - 1)
            if len(values) >= 3:
                length, _ = numeric_value(values[2])
                end = begin + max(0, int(length))
                return make_literal(text[begin:end])
            return make_literal(text[begin:])

        if name == "REPLACE":
            text = self.lexical(values[0])
            pattern = self.lexical(values[1])
            replacement = self.sparql_replacement(self.lexical(values[2]))
            try:
                return make_literal(re.sub(pattern, replacement, text))
            except re.error:
                raise ExprError("invalid replacement regular expression")

        if name == "LANGMATCHES":
            language = self.lexical(values[0]).lower()
            language_range = self.lexical(values[1]).lower()
            return boolean_term(self.lang_matches(language, language_range))

        if name == "STRDT":
            if values[1].get("type") != "uri":
                raise ExprError("STRDT datatype must be an IRI")
            return make_literal(self.lexical(values[0]), values[1]["value"])

        if name == "STRLANG":
            return make_literal(self.lexical(values[0]), lang=self.lexical(values[1]))

        if name == "ENCODE_FOR_URI":
            return make_literal(quote(self.lexical(values[0]), safe=""))

        if name == "ISLITERAL":
            return boolean_term(values[0].get("type") == "literal")
        if name in ("ISURI", "ISIRI"):
            return boolean_term(values[0].get("type") == "uri")
        if name == "ISBLANK":
            return boolean_term(values[0].get("type") == "bnode")
        if name == "ISNUMERIC":
            try:
                numeric_value(values[0])
                return boolean_term(True)
            except ExprError:
                return boolean_term(False)

        if name == "ABS":
            number, kind = numeric_value(values[0])
            return numeric_literal(abs(number), kind)
        if name == "CEIL":
            number, _ = numeric_value(values[0])
            return integer_term(number.to_integral_value(rounding=ROUND_CEILING))
        if name == "FLOOR":
            number, _ = numeric_value(values[0])
            return integer_term(number.to_integral_value(rounding=ROUND_FLOOR))
        if name == "ROUND":
            number, kind = numeric_value(values[0])
            return numeric_literal(
                number.to_integral_value(rounding=ROUND_HALF_UP), kind
            )

        raise ExprError("unsupported function: " + name)

    @staticmethod
    def sparql_replacement(replacement):
        """Translate SPARQL/XPath ``$n`` replacement references to Python."""
        output = []
        i = 0
        while i < len(replacement):
            char = replacement[i]
            if char == "$" and i + 1 < len(replacement):
                j = i + 1
                if replacement[j].isdigit():
                    digits = ""
                    while j < len(replacement) and replacement[j].isdigit():
                        digits += replacement[j]
                        j += 1
                    output.append("\\" + digits)
                    i = j
                    continue
                if replacement[j] == "{":
                    end = replacement.find("}", j + 1)
                    if end >= 0:
                        output.append("\\g<" + replacement[j + 1:end] + ">")
                        i = end + 1
                        continue
            output.append(char)
            i += 1
        return "".join(output)

    @staticmethod
    def lang_matches(language, language_range):
        if language_range == "*":
            return bool(language)
        if language == language_range:
            return True
        if language_range.endswith("*"):
            prefix = language_range[:-1]
            return language.startswith(prefix)
        return language.startswith(language_range + "-")

    # -- aggregates --------------------------------------------------------

    def eval_aggregate(self, node, row, context):
        group_rows = context.group_rows if context and context.group_rows is not None else [row]
        name = node.name

        if name == "COUNT":
            if node.argument is None:
                values = list(group_rows)
            else:
                values = []
                for group_row in group_rows:
                    try:
                        values.append(self.eval_expr(node.argument, group_row, context))
                    except ExprError:
                        pass
            if node.distinct:
                count = len({term_key(value) for value in values if isinstance(value, dict)})
            else:
                count = len(values)
            return integer_term(count)

        collected = []
        for group_row in group_rows:
            try:
                value = self.eval_expr(node.argument, group_row, context)
            except ExprError:
                continue
            collected.append(value)

        if node.distinct:
            unique = {}
            for value in collected:
                unique.setdefault(term_key(value), value)
            collected = list(unique.values())

        if not collected:
            raise ExprError("aggregate has no values")

        if name == "SUM":
            total = Decimal(0)
            kinds = set()
            for value in collected:
                number, kind = numeric_value(value)
                total += number
                kinds.add(kind)
            kind = "integer" if kinds == {"integer"} else (
                "double" if "double" in kinds else "decimal"
            )
            return numeric_literal(total, kind)

        if name == "AVG":
            total = Decimal(0)
            for value in collected:
                number, _ = numeric_value(value)
                total += number
            average = total / Decimal(len(collected))
            return numeric_literal(average, "decimal")

        best = collected[0]
        for value in collected[1:]:
            comparison = compare_order(value, best)
            if name == "MIN" and comparison < 0:
                best = value
            elif name == "MAX" and comparison > 0:
                best = value
        return best


# ---------------------------------------------------------------------------
# Fixture validation and top-level evaluation
# ---------------------------------------------------------------------------


def check_triple(triple):
    if not isinstance(triple, list) or len(triple) != 3:
        raise QueryError("BAD_FIXTURE")
    for term in triple:
        if not isinstance(term, dict) or term.get("type") not in ("uri", "bnode", "literal"):
            raise QueryError("BAD_FIXTURE")
        if not isinstance(term.get("value"), str):
            raise QueryError("BAD_FIXTURE")
        if term["type"] == "literal":
            if term.get("datatype") is not None and not isinstance(term["datatype"], str):
                raise QueryError("BAD_FIXTURE")
            lang = term.get("xml:lang") or term.get("lang")
            if lang is not None and not isinstance(lang, str):
                raise QueryError("BAD_FIXTURE")


def deduplicate_graph(triples):
    graph = []
    seen = set()
    for triple in triples:
        check_triple(triple)
        key = tuple(term_key(term) for term in triple)
        if key not in seen:
            seen.add(key)
            graph.append(triple)
    return graph


def evaluate(fixture):
    if not isinstance(fixture, dict):
        raise QueryError("BAD_FIXTURE")
    query_text = fixture.get("query")
    triples = fixture.get("triples")
    if not isinstance(query_text, str) or not isinstance(triples, list):
        raise QueryError("BAD_FIXTURE")

    query = parse_query(query_text)
    validate_query(query)
    graph = deduplicate_graph(triples)
    engine = Engine(graph)

    where_rows = engine.eval_pattern(query.pattern, [{}])

    if query.projection.star:
        columns = collect_pattern_variables(query.pattern, [])
        projection_items = [ProjectionItem(Var(name), name) for name in columns]
    else:
        projection_items = query.projection.items
        columns = [item.alias for item in projection_items]

    grouped = bool(query.group_by) or query_uses_aggregation(query)
    records = []

    if not grouped:
        for row in where_rows:
            output = {}
            context = EvalContext(engine)
            for item in projection_items:
                try:
                    output[item.alias] = engine.eval_expr(item.expr, row, context)
                except ExprError:
                    # Unbound/error projection expressions are omitted.
                    pass
            sort_row = dict(row)
            sort_row.update(output)
            records.append({"output": output, "sort_row": sort_row, "context": context})
    else:
        groups = []
        group_index = {}
        for row in where_rows:
            key_terms = []
            key_row = {}
            for key_expression in query.group_by:
                try:
                    key_term = engine.eval_expr(key_expression, row, EvalContext(engine))
                except ExprError:
                    key_term = None
                key_terms.append(key_term)
                if isinstance(key_expression, Var):
                    key_row[key_expression.name] = key_term
            key = tuple(
                term_key(term) if isinstance(term, dict) else ("<error>",)
                for term in key_terms
            )
            if key not in group_index:
                group_index[key] = len(groups)
                groups.append({"rows": [], "key_row": key_row})
            groups[group_index[key]]["rows"].append(row)

        if not query.group_by:
            groups = [{"rows": where_rows, "key_row": {}}]

        for group in groups:
            context = EvalContext(engine, group["rows"])
            passed_having = True
            for condition in query.having:
                try:
                    if not engine.eval_filter(condition, group["key_row"], context):
                        passed_having = False
                        break
                except ExprError:
                    passed_having = False
                    break
            if not passed_having:
                continue

            output = {}
            for item in projection_items:
                try:
                    output[item.alias] = engine.eval_expr(
                        item.expr, group["key_row"], context
                    )
                except ExprError:
                    pass
            sort_row = dict(group["key_row"])
            sort_row.update(output)
            records.append({"output": output, "sort_row": sort_row, "context": context})

    if query.projection.distinct:
        seen = set()
        distinct_records = []
        for record in records:
            key = tuple(
                (name, term_key(term))
                for name, term in record["output"].items()
            )
            if key not in seen:
                seen.add(key)
                distinct_records.append(record)
        records = distinct_records

    if query.order_by:
        def compare_records(left_record, right_record):
            for order_key in query.order_by:
                def value_of(record):
                    try:
                        return engine.eval_expr(
                            order_key.expr,
                            record["sort_row"],
                            record["context"],
                        )
                    except ExprError:
                        return None
                left_value = value_of(left_record)
                right_value = value_of(right_record)
                if left_value is None or right_value is None:
                    left_rank = sort_rank(left_value) if left_value is not None else (-1,)
                    right_rank = sort_rank(right_value) if right_value is not None else (-1,)
                    comparison = (left_rank > right_rank) - (left_rank < right_rank)
                else:
                    try:
                        comparison = compare_order(left_value, right_value)
                    except ExprError:
                        comparison = (
                            sort_rank(left_value) > sort_rank(right_value)
                        ) - (sort_rank(left_value) < sort_rank(right_value))
                if order_key.descending:
                    comparison = -comparison
                if comparison:
                    return comparison
            return 0

        records.sort(key=cmp_to_key(compare_records))

    start = max(0, query.offset)
    if query.limit is not None:
        end = start + max(0, query.limit)
        records = records[start:end]
    else:
        records = records[start:]

    bindings = []
    for record in records:
        binding = {}
        for name in columns:
            if name in record["output"]:
                binding[name] = output_term(record["output"][name])
        bindings.append(binding)

    return {"head": {"vars": columns}, "results": {"bindings": bindings}}
