"""Boolean query tokenizer, recursive-descent parser and semantic validator.

Implements the query grammar documented in ``README.md``:

* uppercase-only boolean operators (``AND`` / ``OR`` / ``NOT``);
* double-quoted exact phrases and parenthesised groups;
* attached unary negation (``NOT`` and ``-``);
* ``field:value`` qualifiers with a case-insensitive whitelist;
* calendar date exact values and inclusive/exclusive date ranges;
* a single trailing wildcard ``stem*``;
* implicit ``AND`` between adjacent primaries;
* depth / term-count limits and an all-negative query policy.

The parser returns a plain AST (dicts), a fully parenthesised canonical
string and the derived safety metrics.  All query-level problems raise
:class:`QuerySyntaxError` carrying a stable ``error_code``; malformed case
schemas raise :class:`QuerySchemaError`.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Dict, List, NamedTuple, Optional, Tuple


class QuerySchemaError(ValueError):
    """Raised on malformed case schemas or document definitions."""


class QuerySyntaxError(ValueError):
    """Raised on query-level syntax or constraint errors."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def __str__(self) -> str:  # pragma: no cover - debugging convenience
        return f"[{self.code}] {self.message}"


DEFAULT_ALLOWED_FIELDS: List[str] = ["title", "body", "tag", "author", "date"]
DEFAULT_PREFERRED_DEFAULT_FIELDS: List[str] = ["title", "body"]

_FIELD_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*|[\u4e00-\u9fff]")
_FIELD_PHRASE_RE = re.compile(r'^([A-Za-z_][A-Za-z0-9_]*):"([^"]*)"$')
_ALNUM_RE = re.compile(r"[A-Za-z0-9\u4e00-\u9fff]")

_POLICIES = ("reject", "match_all_minus")


def tokenize_text(text: Any) -> List[str]:
    """Extract lowercase search tokens from arbitrary text.

    Hyphenated runs such as ``gpt-4`` stay a single token; CJK characters are
    emitted individually, matching the documented token grammar.
    """
    if not isinstance(text, str):
        return []
    return _TOKEN_RE.findall(text.lower())


def tokenize_query(query: str) -> List[Tuple[str, str]]:
    """Coarse whitespace-level query token classification.

    Classic ``(kind, text)`` split where standalone ``AND``/``OR``/``NOT``
    are marked ``OP`` and every other whitespace word ``WORD``.  The
    quote/bracket-aware authoritative scan used by :func:`parse_query` is
    :func:`scan_query`.
    """
    if not isinstance(query, str):
        return []
    return [("OP" if word in ("AND", "OR", "NOT") else "WORD", word)
            for word in query.split()]


def parse_iso_date(value: str) -> Optional[date]:
    """Return a real calendar date for ``YYYY-MM-DD`` or ``None``."""
    if not isinstance(value, str):
        return None
    match = _DATE_RE.fullmatch(value.strip())
    if not match:
        return None
    year, month, day = (int(group) for group in match.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None


def resolve_schema(schema: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Validate a raw schema dict and return a normalized resolved schema."""
    if schema is None:
        schema = {}
    if not isinstance(schema, dict):
        raise QuerySchemaError("schema must be a JSON object")

    allowed_raw = schema.get("allowed_fields", DEFAULT_ALLOWED_FIELDS)
    if not isinstance(allowed_raw, list) or not allowed_raw:
        raise QuerySchemaError("schema.allowed_fields must be a non-empty list of field names")
    allowed_fields: List[str] = []
    allowed_set = set()
    for field in allowed_raw:
        if not isinstance(field, str) or not _FIELD_NAME_RE.fullmatch(field):
            raise QuerySchemaError(f"invalid field name in allowed_fields: {field!r}")
        lowered = field.lower()
        if lowered in allowed_set:
            raise QuerySchemaError(
                f"allowed_fields must be unique case-insensitively; duplicate {field!r}")
        allowed_set.add(lowered)
        allowed_fields.append(lowered)

    if "date_fields" in schema:
        date_raw = schema["date_fields"]
        if not isinstance(date_raw, list):
            raise QuerySchemaError("schema.date_fields must be a list of field names")
        date_fields: List[str] = []
        date_set = set()
        for field in date_raw:
            if (not isinstance(field, str) or not _FIELD_NAME_RE.fullmatch(field)
                    or field.lower() not in allowed_set):
                raise QuerySchemaError(
                    f"date_fields entry {field!r} must be a valid field in allowed_fields")
            lowered = field.lower()
            if lowered not in date_set:
                date_set.add(lowered)
                date_fields.append(lowered)
    else:
        date_fields = ["date"] if "date" in allowed_set else []
        date_set = set(date_fields)

    if "default_fields" in schema:
        default_raw = schema["default_fields"]
        if not isinstance(default_raw, list) or not default_raw:
            raise QuerySchemaError("schema.default_fields must be a non-empty list of field names")
        default_fields: List[str] = []
        default_set = set()
        for field in default_raw:
            if (not isinstance(field, str) or not _FIELD_NAME_RE.fullmatch(field)
                    or field.lower() not in allowed_set):
                raise QuerySchemaError(
                    f"default_fields entry {field!r} must be a valid field in allowed_fields")
            lowered = field.lower()
            if lowered in date_set:
                raise QuerySchemaError(
                    f"default_fields cannot contain date field {field!r}")
            if lowered not in default_set:
                default_set.add(lowered)
                default_fields.append(lowered)
    else:
        default_fields = [f for f in DEFAULT_PREFERRED_DEFAULT_FIELDS
                          if f in allowed_set and f not in date_set]
        if not default_fields:
            # Fall back to every non-date allowed field, in declared order.
            default_fields = [f for f in allowed_fields if f not in date_set]
        if not default_fields:
            raise QuerySchemaError(
                "schema.default_fields must resolve to at least one non-date field")

    max_depth = schema.get("max_depth", 8)
    if isinstance(max_depth, bool) or not isinstance(max_depth, int) or max_depth < 1:
        raise QuerySchemaError("schema.max_depth must be an integer >= 1")

    max_terms = schema.get("max_terms", 32)
    if isinstance(max_terms, bool) or not isinstance(max_terms, int) or max_terms < 1:
        raise QuerySchemaError("schema.max_terms must be an integer >= 1")

    policy = schema.get("all_negative_policy", "reject")
    if policy not in _POLICIES:
        raise QuerySchemaError(
            f"schema.all_negative_policy must be one of {_POLICIES}, got {policy!r}")

    return {
        "allowed_fields": allowed_fields,
        "allowed_set": allowed_set,
        "date_fields": date_fields,
        "date_set": date_set,
        "default_fields": default_fields,
        "max_depth": max_depth,
        "max_terms": max_terms,
        "all_negative_policy": policy,
    }


class Token(NamedTuple):
    kind: str   # 'lparen' | 'rparen' | 'unit'
    text: str   # original source span
    pos: int    # absolute start offset
    end: int    # absolute end offset (exclusive)


def scan_query(query: str) -> List[Token]:
    """Scan a query into parenthesis tokens and units.

    Quoted phrases (which may contain spaces) and bracket/brace date ranges
    (which contain `` TO `` and spaces) are consumed as part of one unit.
    An unterminated quote raises ``unclosed_quote``.
    """
    tokens: List[Token] = []
    i, n = 0, len(query)
    while i < n:
        ch = query[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "(":
            tokens.append(Token("lparen", ch, i, i + 1))
            i += 1
            continue
        if ch == ")":
            tokens.append(Token("rparen", ch, i, i + 1))
            i += 1
            continue

        start = i
        while i < n:
            c = query[i]
            if c.isspace() or c == "(" or c == ")":
                break
            if c == '"':
                # Consume the whole quoted span; a missing closing quote is a
                # hard lexical error.
                i += 1
                closed = False
                while i < n:
                    if query[i] == '"':
                        closed = True
                        i += 1
                        break
                    i += 1
                if not closed:
                    raise QuerySyntaxError(
                        "unclosed_quote",
                        "unterminated double-quoted phrase: missing closing '\"'")
                continue
            if c == "[" or c == "{":
                # Consume a bracket/brace span (date range) including spaces.
                i += 1
                while i < n and query[i] not in "]}":
                    i += 1
                if i < n:
                    i += 1  # consume the closing bracket/brace
                continue
            i += 1
        tokens.append(Token("unit", query[start:i], start, i))
    return tokens


def _count_terms(node: Dict[str, Any]) -> int:
    kind = node["kind"]
    if kind in ("and", "or"):
        return _count_terms(node["left"]) + _count_terms(node["right"])
    if kind == "not":
        return _count_terms(node["child"])
    return 1


def _all_negative(node: Dict[str, Any]) -> bool:
    """Structural all-negative predicate defined by the README."""
    kind = node["kind"]
    if kind == "not":
        return not _all_negative(node["child"])
    if kind == "and":
        return _all_negative(node["left"]) and _all_negative(node["right"])
    if kind == "or":
        return _all_negative(node["left"]) or _all_negative(node["right"])
    return False


def format_ast(node: Dict[str, Any]) -> str:
    """Render an AST as the fully parenthesised canonical query string."""
    kind = node["kind"]
    if kind in ("and", "or"):
        return f"({format_ast(node['left'])} {kind.upper()} {format_ast(node['right'])})"
    if kind == "not":
        return f"(NOT {format_ast(node['child'])})"

    field_prefix = f"{node['field']}:" if node.get("field") else ""
    if kind == "date_range":
        left = "[" if node["left_inc"] else "{"
        right = "]" if node["right_inc"] else "}"
        return f"{field_prefix}{left}{node['start']} TO {node['end']}{right}"
    if kind == "date":
        return f"{field_prefix}{node['value']}"
    if kind == "wildcard":
        return f"{field_prefix}{node['value']}*"
    if kind == "phrase":
        return f'{field_prefix}"{" ".join(node["tokens"])}"'
    return f"{field_prefix}{node['value']}"


class _Parser:
    def __init__(self, query: str, schema: Dict[str, Any], tokens: List[Token]):
        self.query = query
        self.schema = schema
        self.tokens = tokens
        self.idx = 0
        self.depth = 0
        self.max_depth_seen = 0

    def peek(self) -> Optional[Token]:
        return self.tokens[self.idx] if self.idx < len(self.tokens) else None

    def advance(self) -> Token:
        token = self.tokens[self.idx]
        self.idx += 1
        return token

    def parse(self) -> Dict[str, Any]:
        ast = self.parse_or()
        leftover = self.peek()
        if leftover is not None:
            if leftover.kind == "rparen":
                raise QuerySyntaxError(
                    "unbalanced_parens", "unmatched ')' without a matching '('")
            raise QuerySyntaxError(
                "invalid_syntax", f"unexpected trailing token {leftover.text!r}")
        term_count = _count_terms(ast)
        if term_count > self.schema["max_terms"]:
            raise QuerySyntaxError(
                "max_terms_exceeded",
                f"leaf term count {term_count} exceeds max_terms "
                f"{self.schema['max_terms']}")
        all_negative = _all_negative(ast)
        if all_negative and self.schema["all_negative_policy"] == "reject":
            raise QuerySyntaxError(
                "all_negative_query",
                "query is purely negative and all_negative_policy is 'reject'; "
                "use 'match_all_minus' to evaluate it against all documents")
        return {
            "ast": ast,
            "canonical": format_ast(ast),
            "depth": self.max_depth_seen,
            "term_count": term_count,
            "all_negative": all_negative,
        }

    # Precedence climb: OR < AND (explicit + implicit) < unary NOT / '-' ----

    def parse_or(self) -> Dict[str, Any]:
        left = self.parse_and()
        while True:
            token = self.peek()
            if token is not None and token.kind == "unit" and token.text == "OR":
                self.advance()
                self._require_binary_operand("OR")
                # OR's right side is a full AND-level expression so that
                # AND (explicit or implicit) binds tighter than OR.
                right = self.parse_and()
                left = {"kind": "or", "left": left, "right": right}
            else:
                return left

    def parse_and(self) -> Dict[str, Any]:
        left = self.parse_unary()
        while True:
            token = self.peek()
            if token is None or token.kind == "rparen":
                return left
            if token.kind == "unit" and token.text == "AND":
                self.advance()
                self._require_binary_operand("AND")
                # The AND loop itself handles further explicit/implicit ANDs
                # (left-associative), so only one unary is consumed here.
                right = self.parse_unary()
                left = {"kind": "and", "left": left, "right": right}
                continue
            if token.kind == "unit" and token.text == "OR":
                return left
            if self._is_operand_start(token):
                # Adjacent primaries receive implicit AND with the same
                # precedence as explicit AND; this loop is left-associative.
                right = self.parse_unary()
                left = {"kind": "and", "left": left, "right": right}
                continue
            return left

    @staticmethod
    def _is_operand_start(token: Token) -> bool:
        if token.kind == "lparen":
            return True
        if token.kind == "unit":
            return token.text not in ("AND", "OR")
        return False

    def _require_binary_operand(self, operator: str) -> None:
        """Validate that a binary operator is followed by an operand start."""
        token = self.peek()
        if token is None:
            raise QuerySyntaxError(
                "invalid_operator", f"operator {operator} must be followed by an operand")
        if token.kind == "rparen":
            raise QuerySyntaxError(
                "invalid_operator", f"operator {operator} must be followed by an operand")
        if token.kind == "unit" and token.text in ("AND", "OR"):
            raise QuerySyntaxError(
                "invalid_operator", f"consecutive boolean operators near {token.text!r}")

    def parse_unary(self) -> Dict[str, Any]:
        token = self.peek()
        if token is None:
            raise QuerySyntaxError("invalid_operator", "expected a query operand")
        if token.kind == "lparen":
            return self.parse_group()
        if token.kind == "rparen":
            raise QuerySyntaxError("unbalanced_parens", "unexpected ')'")

        if token.text == "NOT":
            self.advance()
            return {"kind": "not", "child": self.parse_not_operand()}
        if token.text == "-":
            return self.parse_attached_dash()
        if token.text in ("AND", "OR"):
            raise QuerySyntaxError(
                "invalid_operator",
                f"operator {token.text} cannot appear where an operand is expected")

        self.advance()
        return self.build_unit_node(token)

    def parse_not_operand(self) -> Dict[str, Any]:
        token = self.peek()
        if token is None:
            raise QuerySyntaxError("invalid_negation", "'NOT' requires a following operand")
        if token.kind == "rparen":
            raise QuerySyntaxError("invalid_negation", "'NOT' cannot be followed by ')'")
        if token.kind == "unit" and token.text in ("AND", "OR"):
            raise QuerySyntaxError(
                "invalid_negation", f"'NOT' cannot be followed by {token.text}")
        # NOT is right-associative; parse_unary accepts another NOT / negation.
        return self.parse_unary()

    def parse_attached_dash(self) -> Dict[str, Any]:
        """Handle a standalone '-' token, which must touch its operand."""
        dash = self.advance()
        nxt = self.peek()
        if nxt is None:
            raise QuerySyntaxError("invalid_negation", "negation '-' requires a following operand")
        if nxt.kind == "rparen":
            raise QuerySyntaxError("invalid_negation", "negation '-' cannot be followed by ')'")
        if nxt.pos != dash.end:
            raise QuerySyntaxError(
                "invalid_negation",
                "negation '-' must attach directly to its term, phrase, field or group "
                "(no whitespace between '-' and its operand)")
        child = self.parse_unary()
        return {"kind": "not", "child": child}

    def parse_group(self) -> Dict[str, Any]:
        self.advance()  # consume '('
        self.depth += 1
        self.max_depth_seen = max(self.max_depth_seen, self.depth)
        if self.depth > self.schema["max_depth"]:
            raise QuerySyntaxError(
                "max_depth_exceeded",
                f"parenthesis nesting depth {self.depth} exceeds max_depth "
                f"{self.schema['max_depth']}")
        try:
            token = self.peek()
            if token is not None and token.kind == "rparen":
                self.advance()
                raise QuerySyntaxError("empty_group", "empty parentheses '()' are not allowed")
            node = self.parse_or()
            closing = self.peek()
            if closing is None:
                raise QuerySyntaxError(
                    "unbalanced_parens", "missing closing parenthesis ')'")
            if closing.kind != "rparen":
                raise QuerySyntaxError(
                    "unbalanced_parens", "expected closing parenthesis ')'")
            self.advance()  # consume ')'
            return node
        finally:
            self.depth -= 1

    def check_field_name(self, name: str) -> str:
        if not _FIELD_NAME_RE.fullmatch(name):
            raise QuerySyntaxError(
                "invalid_field_syntax",
                f"field name {name!r} does not match [A-Za-z_][A-Za-z0-9_]*")
        lowered = name.lower()
        if lowered not in self.schema["allowed_set"]:
            allowed = ", ".join(self.schema["allowed_fields"])
            raise QuerySyntaxError(
                "unknown_field",
                f"field {name!r} is not in allowed_fields [{allowed}]")
        return lowered

    def build_unit_node(self, token: Token) -> Dict[str, Any]:
        """Build the leaf/AST node for one scanned unit.

        A single leading ``-`` inside the unit is an attached negation
        (``-spam``, ``-tag:draft``, ``-"x y"``); ``--term`` is rejected.
        The standalone ``-`` token used before ``(...)`` is handled by
        :meth:`parse_attached_dash`.
        """
        raw = token.text
        negated = False
        core = raw
        if raw.startswith("-"):
            if raw.startswith("--"):
                raise QuerySyntaxError(
                    "invalid_negation", f"invalid double negation in token {raw!r}")
            negated = True
            core = raw[1:]
        node = self.parse_leaf_core(core)
        if negated:
            node = {"kind": "not", "child": node}
        return node

    def _phrase_node(self, field_raw: Optional[str], content: str) -> Dict[str, Any]:
        field = self.check_field_name(field_raw) if field_raw is not None else None
        tokens = tokenize_text(content)
        if not tokens:
            raise QuerySyntaxError(
                "empty_phrase", f"phrase {content!r} contains no searchable tokens")
        return {"kind": "phrase", "field": field, "tokens": tokens}

    def parse_leaf_core(self, core: str) -> Dict[str, Any]:
        # Pure quoted phrase: "w1 w2".
        if core.startswith('"'):
            if (len(core) >= 2 and core.endswith('"') and core.count('"') == 2):
                return self._phrase_node(None, core[1:-1])
            raise QuerySyntaxError(
                "invalid_syntax", f"malformed quoted phrase expression {core!r}")

        # Field-qualified phrase: field:"w1 w2".
        match = _FIELD_PHRASE_RE.fullmatch(core)
        if match:
            return self._phrase_node(match.group(1), match.group(2))
        if '"' in core:
            raise QuerySyntaxError(
                "invalid_syntax", f"malformed phrase expression {core!r}")

        if ":" in core:
            field_raw, value = core.split(":", 1)
            if field_raw == "":
                raise QuerySyntaxError(
                    "invalid_field_syntax", "missing field name before ':'")
            field = self.check_field_name(field_raw)
            if value == "":
                raise QuerySyntaxError(
                    "invalid_field_syntax",
                    f"field {field_raw!r} is missing a value after ':'")
        else:
            field = None
            value = core

        # Date range bracket expression.
        if value[:1] in "[{":
            node = self.parse_range_value(value)
            if field is None or field not in self.schema["date_set"]:
                raise QuerySyntaxError(
                    "range_not_allowed",
                    "date ranges are only allowed on schema date_fields")
            node["field"] = field
            return node

        # Date fields accept exact calendar dates and reject wildcards.
        if field is not None and field in self.schema["date_set"]:
            if "*" in value:
                raise QuerySyntaxError(
                    "wildcard_not_allowed",
                    f"wildcards are not allowed on date field {field!r}")
            parsed = parse_iso_date(value)
            if parsed is None:
                raise QuerySyntaxError(
                    "invalid_date",
                    f"{value!r} is not a real calendar date in YYYY-MM-DD format")
            return {"kind": "date", "field": field, "value": parsed.isoformat()}

        # Ordinary fields: wildcard or exact term.
        if "*" in value:
            return self.parse_wildcard_value(value, field)
        return {"kind": "term", "field": field, "value": value.lower()}

    def parse_wildcard_value(self, value: str, field: Optional[str]) -> Dict[str, Any]:
        if value.count("*") != 1 or not value.endswith("*"):
            raise QuerySyntaxError(
                "invalid_wildcard",
                f"wildcard {value!r} must be a single trailing '*' (e.g. 'llm*')")
        stem = value[:-1]
        if not _ALNUM_RE.search(stem):
            raise QuerySyntaxError(
                "invalid_wildcard",
                f"wildcard {value!r} needs at least one alphanumeric character before '*'")
        return {"kind": "wildcard", "field": field, "value": stem.lower()}

    def parse_range_value(self, value: str) -> Dict[str, Any]:
        open_ch = value[0]
        close_ch = value[-1] if len(value) >= 2 else ""
        if open_ch not in "[{" or close_ch not in "]}":
            raise QuerySyntaxError(
                "invalid_range",
                f"malformed date range {value!r}: expected one of [], {{}}, [}}, {{]}}")
        inner = value[1:-1]
        parts = inner.split(" TO ")
        if len(parts) != 2:
            raise QuerySyntaxError(
                "invalid_range",
                f"date range {value!r} must be 'START TO END' with uppercase 'TO'")
        start_raw, end_raw = parts[0].strip(), parts[1].strip()
        start = self._parse_range_bound(start_raw, value)
        end = self._parse_range_bound(end_raw, value)

        if start == "*" and end == "*":
            raise QuerySyntaxError("invalid_range", "date range '[* TO *]' is not allowed")

        if isinstance(start, date) and isinstance(end, date):
            if start > end:
                raise QuerySyntaxError(
                    "reversed_date_range",
                    f"date range {value!r} has start {start_raw} after end {end_raw}")
            if start == end and (open_ch == "{" or close_ch == "}"):
                raise QuerySyntaxError(
                    "empty_date_range",
                    f"date range {value!r} is empty: equal bounds with an exclusive boundary")

        start_out = "*" if start == "*" else start.isoformat()
        end_out = "*" if end == "*" else end.isoformat()
        return {
            "kind": "date_range",
            "start": start_out,
            "end": end_out,
            "left_inc": open_ch == "[",
            "right_inc": close_ch == "]",
        }

    @staticmethod
    def _parse_range_bound(bound: str, raw_range: str) -> Any:
        if bound == "*":
            return "*"
        parsed = parse_iso_date(bound)
        if parsed is None:
            raise QuerySyntaxError(
                "invalid_date",
                f"date range {raw_range!r} has invalid bound {bound!r}; "
                "expected '*' or a real YYYY-MM-DD date")
        return parsed


def parse_query(query: str, schema: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Parse and validate ``query`` against ``schema``.

    Returns ``{"ast", "canonical", "depth", "term_count", "all_negative",
    "schema"}`` or raises :class:`QuerySyntaxError` /
    :class:`QuerySchemaError`.
    """
    resolved = resolve_schema(schema)
    if not isinstance(query, str) or not query.strip():
        raise QuerySyntaxError("empty_query", "query must be a non-empty string")

    tokens = scan_query(query)
    if not tokens:
        raise QuerySyntaxError("empty_query", "query is empty")

    parser = _Parser(query, resolved, tokens)
    result = parser.parse()
    result["schema"] = resolved
    return result
