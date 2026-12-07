"""Parse and replay a small, resilient subset of Mozilla Fluent 1.0.

The CLI reads a JSON fixture whose ``resource`` field contains FTL source and
whose ``queries`` list describes sequential preview/online replay requests.
The implementation uses only the Python standard library.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.setrecursionlimit(max(10000, sys.getrecursionlimit()))

# Fluent uses U+2068 FIRST STRONG ISOLATE and U+2069 POP DIRECTIONAL ISOLATE.
ISOLATE_START = "\u2068"
ISOLATE_END = "\u2069"
MAX_PLACEABLES = 10000
MAX_REFERENCE_DEPTH = 1000

IDENT_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
ENTRY_START_RE = re.compile(
    r"^(?P<key>-?[A-Za-z][A-Za-z0-9_-]*)[ \t]*=[ \t]*(?P<rest>.*)$"
)
ATTR_START_RE = re.compile(
    r"^[ \t]+\.(?P<name>[A-Za-z][A-Za-z0-9_-]*)[ \t]*=[ \t]*(?P<rest>.*)$"
)
NUMERIC_STRING_RE = re.compile(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
RULE_TOKEN_RE = re.compile(
    r"\s+|(?P<op>!=|=|%|\.\.)|(?P<comma>,)|"
    r"(?P<keyword>and|or)|(?P<number>\d+)|(?P<identifier>[A-Za-z]+)"
)


class BadFixture(ValueError):
    """The JSON fixture does not satisfy the replay input contract."""


class FluentSyntaxError(Exception):
    def __init__(self, message: str, line: int):
        super().__init__(message)
        self.line = line


def diagnostic(code: str, target: Any, line: int) -> Dict[str, Any]:
    return {"code": code, "target": "" if target is None else str(target), "line": int(line)}


def validate_fixture(data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict):
        raise BadFixture("fixture must be a JSON object")

    source = data.get("resource")
    queries = data.get("queries")
    if not isinstance(source, str) or not isinstance(queries, list):
        raise BadFixture("resource and queries are required")

    normalized_queries: List[Dict[str, Any]] = []
    for query in queries:
        if not isinstance(query, dict):
            raise BadFixture("each query must be an object")
        query_id = query.get("id")
        if not isinstance(query_id, str):
            raise BadFixture("query.id must be a string")

        variables = query.get("vars", {})
        if variables is None:
            variables = {}
        if not isinstance(variables, dict):
            raise BadFixture("query.vars must be an object")
        for name, value in variables.items():
            if not isinstance(name, str) or not isinstance(value, (str, int, float)):
                raise BadFixture("query.vars values must be strings or numbers")

        normalized_queries.append({"id": query_id, "vars": dict(variables)})

    locale = data.get("locale", "en")
    if not isinstance(locale, str):
        raise BadFixture("locale must be a string")
    use_isolating = data.get("use_isolating", False)
    if not isinstance(use_isolating, bool):
        raise BadFixture("use_isolating must be a boolean")

    return {
        "resource": source,
        "queries": normalized_queries,
        "locale": locale or "en",
        "use_isolating": use_isolating,
    }


# ---------------------------------------------------------------------------
# CLDR cardinal plural rules shipped with the workspace fixture
# ---------------------------------------------------------------------------

_CARDINAL_CACHE: Optional[Dict[str, Dict[str, str]]] = None


def load_cardinal_rules() -> Dict[str, Dict[str, str]]:
    global _CARDINAL_CACHE
    if _CARDINAL_CACHE is None:
        try:
            path = Path(__file__).resolve().parent / "fixtures" / "cldr_cardinal.json"
            with path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            rules = data.get("cardinal", {}) if isinstance(data, dict) else {}
            _CARDINAL_CACHE = rules if isinstance(rules, dict) else {}
        except Exception:
            # The CLI remains usable if the auxiliary data file is absent.
            _CARDINAL_CACHE = {}
    return _CARDINAL_CACHE


def plural_operands(value: Any) -> Optional[Dict[str, int]]:
    """Return the CLDR operands used by the rule expressions in the fixture."""
    try:
        if isinstance(value, bool):
            decimal = Decimal(int(value))
        elif isinstance(value, int):
            decimal = Decimal(value)
        elif isinstance(value, float):
            decimal = Decimal(str(value))
            if decimal == decimal.to_integral_value():
                decimal = Decimal(int(decimal))
        elif isinstance(value, str):
            decimal = Decimal(value.strip())
        else:
            return None
    except Exception:
        return None

    if not decimal.is_finite():
        return None

    absolute = abs(decimal)
    integer = int(absolute.to_integral_value(rounding=ROUND_FLOOR))
    _, digits, exponent = absolute.as_tuple()

    if exponent >= 0:
        visible_fractions = 0
        without_trailing_zeroes = 0
        fractional_digits = 0
        trimmed_fractional = 0
    else:
        visible_fractions = -exponent
        digit_text = "".join(str(digit) for digit in digits)
        if len(digit_text) < visible_fractions:
            digit_text = digit_text.zfill(visible_fractions)
        fraction = digit_text[-visible_fractions:]
        fractional_digits = int(fraction) if fraction else 0
        trimmed = fraction.rstrip("0")
        without_trailing_zeroes = len(trimmed)
        trimmed_fractional = int(trimmed) if trimmed else 0

    numeric_n = integer if visible_fractions == 0 else float(absolute)
    return {
        "n": numeric_n,
        "i": integer,
        "v": visible_fractions,
        "w": without_trailing_zeroes,
        "f": fractional_digits,
        "t": trimmed_fractional,
        "e": 0,
    }


def coerce_number(value: Any) -> Optional[Any]:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"[-+]?\d+", text):
            return int(text)
        if NUMERIC_STRING_RE.fullmatch(text):
            try:
                return float(text)
            except ValueError:
                return None
    return None


class _RuleExpression:
    """Small evaluator for the CLDR rule syntax used in cldr_cardinal.json."""

    def __init__(self, text: str, operands: Dict[str, int]):
        self.operands = operands
        self.tokens: List[Tuple[str, str]] = []
        position = 0
        while position < len(text):
            match = RULE_TOKEN_RE.match(text, position)
            if not match:
                raise ValueError("unsupported plural rule")
            kind = match.lastgroup
            value = match.group()
            if kind is not None:
                if kind == "keyword":
                    kind = "kw"
                self.tokens.append((kind, value))
            position = match.end()
        self.position = 0

    def peek(self) -> Optional[Tuple[str, str]]:
        if self.position < len(self.tokens):
            return self.tokens[self.position]
        return None

    def take(self) -> Tuple[str, str]:
        token = self.tokens[self.position]
        self.position += 1
        return token

    def parse(self) -> bool:
        return self.parse_or()

    def parse_or(self) -> bool:
        result = self.parse_and()
        while self.peek() == ("kw", "or"):
            self.take()
            result = bool(result) or self.parse_and()
        return result

    def parse_and(self) -> bool:
        result = self.parse_comparison()
        while self.peek() == ("kw", "and"):
            self.take()
            result = bool(result) and self.parse_comparison()
        return result

    def parse_comparison(self) -> bool:
        left = self.parse_modulo()
        token = self.peek()
        if token is not None and token[0] == "op" and token[1] in ("=", "!="):
            operator = self.take()[1]
            items = self.parse_value_list()
            matched = self.matches_set(left, items)
            return matched if operator == "=" else not matched
        return bool(left)

    def parse_modulo(self) -> Any:
        value = self.parse_primary()
        while self.peek() == ("op", "%"):
            self.take()
            right = self.parse_primary()
            value = value % right
        return value

    def parse_primary(self) -> Any:
        token = self.take()
        kind, value = token
        if kind == "number":
            return int(value)
        if kind == "identifier":
            return self.operands.get(value, 0)
        raise ValueError("unexpected plural rule token")

    def parse_value_list(self) -> List[Tuple[str, int, Optional[int]]]:
        items: List[Tuple[str, int, Optional[int]]] = []
        while True:
            token = self.take()
            if token[0] != "number":
                raise ValueError("expected plural rule number")
            start = int(token[1])
            if self.peek() == ("op", ".."):
                self.take()
                end_token = self.take()
                if end_token[0] != "number":
                    raise ValueError("expected range end")
                items.append(("range", start, int(end_token[1])))
            else:
                items.append(("number", start, None))

            if self.peek() == ("comma", ","):
                self.take()
                continue
            break
        return items

    @staticmethod
    def matches_set(left: Any, items: List[Tuple[str, int, Optional[int]]]) -> bool:
        for kind, start, end in items:
            if kind == "number":
                if left == start:
                    return True
            elif end is not None and start <= left <= end:
                return True
        return False


def evaluate_plural_rule(expression: str, operands: Dict[str, int]) -> bool:
    try:
        return _RuleExpression(expression, operands).parse()
    except Exception:
        return False


def cardinal_category(locale: str, value: Any, rules: Optional[Dict[str, Dict[str, str]]] = None) -> str:
    operands = plural_operands(value)
    if operands is None:
        return "other"
    if rules is None:
        rules = load_cardinal_rules()

    requested = str(locale or "en").strip().replace("_", "-").lower()
    base_language = re.split(r"[-_]", str(locale or "en"), maxsplit=1)[0].lower()
    group: Optional[Dict[str, str]] = None

    for key, rule in rules.items():
        tokens = [token.lower() for token in key.split() if token]
        if requested in tokens or base_language in tokens:
            group = rule
            break

    if not isinstance(group, dict):
        return "other"

    for category in ("zero", "one", "two", "few", "many"):
        expression = group.get(category)
        if isinstance(expression, str) and evaluate_plural_rule(expression, operands):
            return category
    return "other"


# ---------------------------------------------------------------------------
# Fluent syntax tree and recursive-descent parser
# ---------------------------------------------------------------------------


@dataclass
class Entry:
    key: str
    line: int
    value: Optional[List[Dict[str, Any]]]
    attributes: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)


@dataclass
class ParsedResource:
    diagnostics: List[Dict[str, Any]]
    entries: Dict[str, Entry] = field(default_factory=dict)
    attributes: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)


def unescape_text(raw: str) -> str:
    """Decode the limited escapes permitted in Fluent message text."""
    result: List[str] = []
    index = 0
    while index < len(raw):
        if raw[index] == "\\" and index + 1 < len(raw) and raw[index + 1] in ("{", "}", "\\"):
            result.append(raw[index + 1])
            index += 2
        else:
            result.append(raw[index])
            index += 1
    return "".join(result)


class PatternParser:
    def __init__(self, source: str, first_line: int = 1):
        self.source = source
        self.length = len(source)
        self.index = 0
        self.first_line = first_line

    def fail(self, message: str, position: Optional[int] = None) -> None:
        if position is None:
            position = self.index
        line = self.first_line + self.source.count("\n", 0, position)
        raise FluentSyntaxError(message, line)

    def peek(self, offset: int = 0) -> str:
        position = self.index + offset
        return self.source[position] if position < self.length else ""

    def skip_whitespace(self) -> None:
        while self.index < self.length and self.source[self.index] in " \t\r\n":
            self.index += 1

    def skip_horizontal_whitespace(self) -> None:
        while self.index < self.length and self.source[self.index] in " \t":
            self.index += 1

    def parse_pattern(self, variant_body: bool = False) -> List[Dict[str, Any]]:
        elements: List[Dict[str, Any]] = []
        text_buffer: List[str] = []

        def flush_text() -> None:
            if not text_buffer:
                return
            raw = "".join(text_buffer)
            text_buffer.clear()
            text = unescape_text(raw)
            if text:
                elements.append({"t": "text", "v": text})

        while self.index < self.length:
            char = self.source[self.index]

            if variant_body and self.is_variant_marker_start(self.index):
                break

            if char == "\\" and self.index + 1 < self.length:
                next_char = self.source[self.index + 1]
                if next_char in ("{", "}", "\\"):
                    text_buffer.append(self.source[self.index:self.index + 2])
                    self.index += 2
                    continue
                text_buffer.append(char)
                self.index += 1
                continue

            if char == "{":
                flush_text()
                expression = self.parse_placeable()
                elements.append({"t": "place", "e": expression})
                continue

            if char == "}":
                if variant_body:
                    break
                self.fail("unexpected '}' in message pattern")

            if char == "\n" and variant_body and self.variant_boundary_ahead():
                break

            text_buffer.append(char)
            self.index += 1

        flush_text()
        if elements and elements[-1].get("t") == "text":
            elements[-1]["v"] = elements[-1]["v"].rstrip()
        return elements

    def is_variant_marker_start(self, position: int) -> bool:
        if position >= self.length:
            return False
        probe = position
        if self.source[probe] == "*":
            probe += 1
            while probe < self.length and self.source[probe] in " \t":
                probe += 1
        if probe >= self.length or self.source[probe] != "[":
            return False
        if probe == position and position > 0 and self.source[position - 1] == "\\":
            return False

        key_start = probe + 1
        key_end = key_start
        if key_end >= self.length or not (
            self.source[key_end].isalnum() or self.source[key_end] in "_-"
        ):
            return False
        while key_end < self.length and (
            self.source[key_end].isalnum() or self.source[key_end] in "_-"
        ):
            key_end += 1
        return key_end < self.length and self.source[key_end] == "]"

    def variant_boundary_ahead(self) -> bool:
        # The current character is the newline ending the previous variant line.
        position = self.index + 1
        while position < self.length and self.source[position] in " \t":
            position += 1
        if position >= self.length:
            return False
        if self.source[position] == "}":
            return True

        if self.source[position] == "*":
            position += 1
            while position < self.length and self.source[position] in " \t":
                position += 1

        if position < self.length and self.source[position] == "[":
            key_start = position + 1
            key_end = key_start
            while key_end < self.length and (
                self.source[key_end].isalnum() or self.source[key_end] in "_-"
            ):
                key_end += 1
            if key_end > key_start and key_end < self.length and self.source[key_end] == "]":
                return True
        return False

    def parse_placeable(self) -> Dict[str, Any]:
        self.index += 1  # consume '{'
        self.skip_whitespace()
        expression = self.parse_expression()
        self.skip_whitespace()
        if self.peek() != "}":
            self.fail("missing closing '}' for placeable")
        self.index += 1
        return expression

    def parse_expression(self) -> Dict[str, Any]:
        self.skip_whitespace()
        char = self.peek()
        if char == "":
            self.fail("unexpected end of expression")
        if char == "$":
            expression = self.parse_variable()
        elif char == '"':
            expression = self.parse_string_literal()
        elif char.isdigit() or (char == "-" and self.peek(1).isdigit()):
            expression = self.parse_number_literal()
        elif char.isalpha() or char == "-":
            expression = self.parse_reference_or_call()
        else:
            self.fail(f"unexpected character {char!r} in expression")

        self.skip_whitespace()
        if self.peek() == "-" and self.peek(1) == ">":
            self.index += 2
            variants = self.parse_variants()
            return {"k": "select", "selector": expression, "variants": variants}
        return expression

    def parse_variable(self) -> Dict[str, Any]:
        self.index += 1  # consume '$'
        match = IDENT_RE.match(self.source, self.index)
        if not match:
            self.fail("invalid variable name")
        self.index = match.end()
        return {"k": "var", "name": match.group()}

    def parse_string_literal(self) -> Dict[str, Any]:
        self.index += 1  # consume opening quote
        characters: List[str] = []
        escape_map = {'"': '"', "\\": "\\", "n": "\n", "t": "\t", "r": "\r"}

        while self.index < self.length:
            char = self.source[self.index]
            if char == '"':
                self.index += 1
                return {"k": "literal", "value": "".join(characters)}
            if char == "\\":
                self.index += 1
                if self.index >= self.length:
                    self.fail("unterminated string escape")
                escape = self.source[self.index]
                if escape in escape_map:
                    characters.append(escape_map[escape])
                    self.index += 1
                elif escape == "u":
                    hex_value = self.source[self.index + 1:self.index + 5]
                    if not re.fullmatch(r"[0-9a-fA-F]{4}", hex_value):
                        self.fail("invalid \\u escape in string literal")
                    characters.append(chr(int(hex_value, 16)))
                    self.index += 5
                elif escape == "U":
                    hex_value = self.source[self.index + 1:self.index + 9]
                    if not re.fullmatch(r"[0-9a-fA-F]{8}", hex_value):
                        self.fail("invalid \\U escape in string literal")
                    characters.append(chr(int(hex_value, 16)))
                    self.index += 9
                else:
                    # Be lenient with unknown escapes in recovered resources.
                    characters.append(escape)
                    self.index += 1
            else:
                if char == "\n":
                    self.fail("unterminated string literal")
                characters.append(char)
                self.index += 1
        self.fail("unterminated string literal")

    def parse_number_literal(self) -> Dict[str, Any]:
        match = NUMERIC_STRING_RE.match(self.source, self.index)
        if not match:
            self.fail("invalid number literal")
        text = match.group()
        self.index = match.end()
        if "." in text or "e" in text.lower():
            return {"k": "literal", "value": float(text)}
        return {"k": "literal", "value": int(text)}

    def parse_reference_or_call(self) -> Dict[str, Any]:
        had_leading_dash = False
        if self.peek() == "-" and self.peek(1).isalpha():
            had_leading_dash = True
            self.index += 1

        match = IDENT_RE.match(self.source, self.index)
        if not match:
            self.fail("invalid identifier")
        parts = [match.group()]
        self.index = match.end()

        while self.peek() == ".":
            self.index += 1
            match = IDENT_RE.match(self.source, self.index)
            if not match:
                self.fail("invalid attribute reference")
            parts.append(match.group())
            self.index = match.end()

        name = ("-" if had_leading_dash else "") + ".".join(parts)
        self.skip_whitespace()

        if self.peek() == "(":
            arguments = self.parse_arguments()
            return {"k": "ref", "name": name, "args": arguments}
        return {"k": "ref", "name": name}

    def parse_arguments(self) -> List[Dict[str, Any]]:
        self.index += 1  # consume '('
        arguments: List[Dict[str, Any]] = []
        self.skip_whitespace()
        if self.peek() == ")":
            self.index += 1
            return arguments

        while True:
            self.skip_whitespace()
            saved_index = self.index
            name_match = IDENT_RE.match(self.source, self.index)
            named_name: Optional[str] = None

            if name_match:
                after_name = name_match.end()
                probe = after_name
                while probe < self.length and self.source[probe] in " \t\r\n":
                    probe += 1
                if probe < self.length and self.source[probe] == ":":
                    named_name = name_match.group()
                    self.index = probe + 1
                    self.skip_whitespace()
                    value = self.parse_expression()
                    arguments.append({"name": named_name, "value": value})
                else:
                    self.index = saved_index
                    arguments.append({"name": None, "value": self.parse_expression()})
            else:
                arguments.append({"name": None, "value": self.parse_expression()})

            self.skip_whitespace()
            if self.peek() == ",":
                self.index += 1
                self.skip_whitespace()
                if self.peek() == ")":
                    self.index += 1
                    break
                continue
            if self.peek() == ")":
                self.index += 1
                break
            self.fail("expected ',' or ')' in call arguments")

        return arguments

    def parse_variants(self) -> List[Dict[str, Any]]:
        variants: List[Dict[str, Any]] = []
        self.skip_whitespace()

        while self.peek() != "}":
            if self.peek() == "":
                self.fail("unterminated select expression")

            is_default = False
            if self.peek() == "*":
                is_default = True
                self.index += 1
                self.skip_horizontal_whitespace()

            if self.peek() != "[":
                self.fail("expected variant key")
            self.index += 1
            self.skip_whitespace()

            if self.peek().isdigit() or (self.peek() == "-" and self.peek(1).isdigit()):
                key_expression = self.parse_number_literal()
                key = {"type": "number", "value": key_expression["value"]}
            elif self.peek().isalpha():
                match = IDENT_RE.match(self.source, self.index)
                if not match:
                    self.fail("invalid variant key")
                self.index = match.end()
                key = {"type": "identifier", "name": match.group()}
            else:
                self.fail("invalid variant key")

            self.skip_whitespace()
            if self.peek() != "]":
                self.fail("missing ']' after variant key")
            self.index += 1

            # Whitespace between the key and pattern is formatting only.
            self.skip_whitespace()
            pattern = self.parse_pattern(variant_body=True)
            variants.append({"key": key, "default": is_default, "pattern": pattern})
            self.skip_whitespace()

        if not variants:
            self.fail("select expression has no variants")
        return variants


def common_indent(lines: List[Tuple[int, str]]) -> int:
    indents: List[int] = []
    for _, text in lines:
        if text.strip():
            match = re.match(r"[ \t]*", text)
            indents.append(len(match.group(0)))
    return min(indents) if indents else 0


def build_pattern_source(segment: Dict[str, Any]) -> Optional[Tuple[str, int]]:
    records: List[Tuple[int, str]] = []
    inline = segment.get("inline") or ""
    if inline.strip():
        records.append((segment["line"], inline.strip()))

    continuation = list(segment.get("cont", []))
    while continuation and not continuation[-1][1].strip():
        continuation.pop()

    indent = common_indent(continuation)
    for line_number, text in continuation:
        if not text.strip():
            records.append((line_number, ""))
            continue
        leading = re.match(r"[ \t]*", text).group(0)
        cut = min(indent, len(leading))
        records.append((line_number, text[cut:].rstrip()))

    if not any(text for _, text in records):
        return None
    return "\n".join(text for _, text in records), records[0][0]


def split_entry_segments(match: re.Match, body: List[Tuple[int, str]], header_line: int) -> List[Dict[str, Any]]:
    value_segment = {
        "kind": "value",
        "name": None,
        "line": header_line,
        "inline": match.group("rest"),
        "cont": [],
    }
    segments = [value_segment]
    current = value_segment

    for line_number, text in body:
        attribute_match = ATTR_START_RE.match(text)
        if attribute_match:
            current = {
                "kind": "attribute",
                "name": attribute_match.group("name"),
                "line": line_number,
                "inline": attribute_match.group("rest"),
                "cont": [],
            }
            segments.append(current)
        else:
            current["cont"].append((line_number, text))

    return segments


def raw_brace_delta(text: str) -> int:
    """Net brace count for line-boundary recovery, ignoring string contents."""
    depth = 0
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
    return depth


def parse_resource(source: str) -> ParsedResource:
    diagnostics: List[Dict[str, Any]] = []
    entries: Dict[str, Entry] = {}
    attributes: Dict[str, List[Dict[str, Any]]] = {}
    lines = source.splitlines()
    index = 0

    while index < len(lines):
        line = lines[index]
        line_number = index + 1

        if not line.strip() or line.startswith("#") or line.startswith("//"):
            index += 1
            continue

        entry_match = ENTRY_START_RE.match(line)
        if not entry_match:
            # A recoverable bad top-level entry. The name is genuinely unknown.
            diagnostics.append(diagnostic("SYNTAX", "", line_number))
            index += 1
            continue

        key = entry_match.group("key")
        header_line = line_number
        index += 1

        body: List[Tuple[int, str]] = []
        body_depth = raw_brace_delta(entry_match.group("rest"))
        while index < len(lines):
            body_line = lines[index]
            starts_at_column_zero = bool(body_line) and body_line[0] not in " \t"

            if starts_at_column_zero and body_depth <= 0:
                break
            if starts_at_column_zero and (
                ENTRY_START_RE.match(body_line)
                or body_line.startswith("#")
                or body_line.startswith("//")
            ):
                # An unclosed malformed construct should not swallow the next
                # plausible entry; the current block reports its own syntax.
                break

            body.append((index + 1, body_line))
            body_depth += raw_brace_delta(body_line)
            index += 1

        segments = split_entry_segments(entry_match, body, header_line)
        key_is_duplicate = key in entries
        if key_is_duplicate:
            diagnostics.append(diagnostic("DUPLICATE_ID", key, header_line))

        value_segment = segments[0]
        value_pattern: Optional[List[Dict[str, Any]]] = None
        value_is_valid = True
        value_source = build_pattern_source(value_segment)
        if value_source is not None:
            try:
                value_pattern = PatternParser(value_source[0], value_source[1]).parse_pattern()
            except FluentSyntaxError as error:
                value_is_valid = False
                diagnostics.append(diagnostic("SYNTAX", key, error.line))
            except Exception:
                value_is_valid = False
                diagnostics.append(diagnostic("SYNTAX", key, header_line))

        parsed_attributes: List[Tuple[str, str, List[Dict[str, Any]], bool]] = []
        seen_attribute_names: set = set()

        for segment in segments[1:]:
            attribute_name = segment["name"]
            full_key = f"{key}.{attribute_name}"
            is_duplicate = full_key in attributes or attribute_name in seen_attribute_names
            if is_duplicate:
                diagnostics.append(diagnostic("DUPLICATE_ID", full_key, segment["line"]))
            seen_attribute_names.add(attribute_name)

            attribute_source = build_pattern_source(segment)
            if attribute_source is None:
                pattern: List[Dict[str, Any]] = []
            else:
                try:
                    pattern = PatternParser(
                        attribute_source[0], attribute_source[1]
                    ).parse_pattern()
                except FluentSyntaxError as error:
                    diagnostics.append(diagnostic("SYNTAX", full_key, error.line))
                    continue
                except Exception:
                    diagnostics.append(diagnostic("SYNTAX", full_key, segment["line"]))
                    continue

            parsed_attributes.append((attribute_name, full_key, pattern, is_duplicate))

        # A broken message value prevents that whole entry from being loaded.
        # Valid attributes on otherwise independent entries are still retained.
        if key_is_duplicate or not value_is_valid:
            continue

        entry = Entry(key=key, line=header_line, value=value_pattern, attributes={})
        entries[key] = entry

        for attribute_name, full_key, pattern, is_duplicate in parsed_attributes:
            if is_duplicate:
                continue
            entry.attributes[attribute_name] = pattern
            attributes[full_key] = pattern

    diagnostics.sort(key=lambda item: item["line"])
    return ParsedResource(diagnostics=diagnostics, entries=entries, attributes=attributes)


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


def scalar_to_text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def expression_target(expression: Dict[str, Any]) -> str:
    kind = expression.get("k")
    if kind == "var":
        return "$" + str(expression.get("name", ""))
    if kind == "ref":
        return str(expression.get("name", ""))
    if kind == "select":
        return expression_target(expression.get("selector", {}))
    return ""


class EvalContext:
    def __init__(
        self,
        resource: ParsedResource,
        variables: Dict[str, Any],
        locale: str,
        use_isolating: bool,
        cardinal_rules: Dict[str, Dict[str, str]],
    ):
        self.resource = resource
        self.initial_variables = dict(variables or {})
        self.variable_scopes: List[Dict[str, Any]] = [self.initial_variables]
        self.locale = locale
        self.use_isolating = use_isolating
        self.cardinal_rules = cardinal_rules
        self.errors: List[Dict[str, str]] = []
        self.active_references: List[str] = []
        self.placeable_count = 0
        self.limit_reported = False

    def add_error(self, code: str, target: Any) -> None:
        self.errors.append({"code": code, "target": "" if target is None else str(target)})

    def lookup_variable(self, name: str) -> Tuple[Any, bool]:
        for scope in reversed(self.variable_scopes):
            if name in scope:
                return scope[name], True
        return None, False

    def render_pattern(self, pattern: Optional[List[Dict[str, Any]]]) -> str:
        output: List[str] = []
        for element in pattern or []:
            if element.get("t") == "text":
                output.append(str(element.get("v", "")))
            else:
                output.append(self.render_placeable(element.get("e", {})))
        return "".join(output)

    def render_placeable(self, expression: Dict[str, Any]) -> str:
        target = expression_target(expression)
        self.placeable_count += 1
        if self.placeable_count > MAX_PLACEABLES:
            if not self.limit_reported:
                self.limit_reported = True
                self.add_error("PLACEABLE_LIMIT", target)
            return "{" + target + "}"

        error_count_before = len(self.errors)
        rendered = self.render_expression(expression)
        if self.use_isolating and len(self.errors) == error_count_before:
            return ISOLATE_START + rendered + ISOLATE_END
        return rendered

    def is_function_call(self, expression: Dict[str, Any]) -> bool:
        return (
            expression.get("k") == "ref"
            and "args" in expression
            and not str(expression.get("name", "")).startswith("-")
            and "." not in str(expression.get("name", ""))
        )

    def render_expression(self, expression: Dict[str, Any]) -> str:
        kind = expression.get("k")

        if kind == "var":
            name = str(expression.get("name", ""))
            value, found = self.lookup_variable(name)
            if not found:
                self.add_error("MISSING_VARIABLE", "$" + name)
                return "{$" + name + "}"
            return scalar_to_text(value)

        if kind == "literal":
            return scalar_to_text(expression.get("value", ""))

        if kind == "ref":
            if self.is_function_call(expression):
                name = str(expression.get("name", ""))
                self.add_error("UNKNOWN_FUNCTION", name)
                return "{" + name + "}"
            return self.render_reference(expression)

        if kind == "select":
            return self.render_select(expression)

        return "{" + expression_target(expression) + "}"

    def resolve_scalar(self, expression: Dict[str, Any]) -> Any:
        kind = expression.get("k")
        if kind == "var":
            name = str(expression.get("name", ""))
            value, found = self.lookup_variable(name)
            if not found:
                self.add_error("MISSING_VARIABLE", "$" + name)
                return None
            return value
        if kind == "literal":
            return expression.get("value")
        if kind == "ref":
            if self.is_function_call(expression):
                self.add_error("UNKNOWN_FUNCTION", str(expression.get("name", "")))
                return None
            return self.render_reference(expression)
        if kind == "select":
            return self.render_select(expression)
        return None

    def render_reference(self, expression: Dict[str, Any]) -> str:
        name = str(expression.get("name", ""))
        argument_overlay: Dict[str, Any] = {}

        arguments = expression.get("args")
        if arguments is not None:
            for argument in arguments:
                value = self.resolve_scalar(argument.get("value", {}))
                parameter_name = argument.get("name")
                if isinstance(parameter_name, str):
                    argument_overlay[parameter_name] = "" if value is None else value

        if name in self.active_references:
            self.add_error("CYCLE", name)
            return "{" + name + "}"
        if len(self.active_references) >= MAX_REFERENCE_DEPTH:
            self.add_error("PLACEABLE_LIMIT", name)
            return "{" + name + "}"

        attribute_pattern = self.resource.attributes.get(name)
        entry = self.resource.entries.get(name)

        if attribute_pattern is None and entry is None:
            self.add_error("MISSING_REFERENCE", name)
            return "{" + name + "}"

        if attribute_pattern is None and entry is not None and entry.value is None:
            self.add_error("NO_VALUE", name)
            return "{" + name + "}"

        pattern = attribute_pattern if attribute_pattern is not None else entry.value
        self.active_references.append(name)
        if argument_overlay:
            self.variable_scopes.append(argument_overlay)
        try:
            return self.render_pattern(pattern)
        finally:
            if argument_overlay:
                self.variable_scopes.pop()
            self.active_references.pop()

    def choose_variant(
        self, variants: List[Dict[str, Any]], selector_value: Any
    ) -> Optional[Dict[str, Any]]:
        default_variant: Optional[Dict[str, Any]] = None
        for variant in variants:
            if variant.get("default"):
                default_variant = variant
                break
        if default_variant is None and variants:
            default_variant = variants[-1]

        if selector_value is None:
            return default_variant

        numeric_value = coerce_number(selector_value)
        if numeric_value is not None:
            for variant in variants:
                key = variant.get("key", {})
                if key.get("type") == "number" and key.get("value") == numeric_value:
                    return variant

            category = cardinal_category(self.locale, numeric_value, self.cardinal_rules)
            for variant in variants:
                key = variant.get("key", {})
                if key.get("type") == "identifier" and key.get("name") == category:
                    return variant
            return default_variant

        selector_text = str(selector_value)
        for variant in variants:
            key = variant.get("key", {})
            if key.get("type") == "identifier" and key.get("name") == selector_text:
                return variant
        return default_variant

    def render_select(self, expression: Dict[str, Any]) -> str:
        selector_value = self.resolve_scalar(expression.get("selector", {}))
        variant = self.choose_variant(expression.get("variants", []), selector_value)
        if variant is None:
            return ""
        return self.render_pattern(variant.get("pattern", []))


def format_query(
    resource: ParsedResource,
    query: Dict[str, Any],
    locale: str,
    use_isolating: bool,
    cardinal_rules: Dict[str, Dict[str, str]],
) -> Dict[str, Any]:
    query_id = query["id"]
    variables = query.get("vars", {})
    context = EvalContext(resource, variables, locale, use_isolating, cardinal_rules)

    if query_id in resource.attributes:
        pattern = resource.attributes[query_id]
        context.active_references.append(query_id)
        try:
            value = context.render_pattern(pattern)
        finally:
            context.active_references.pop()
    elif query_id in resource.entries:
        entry = resource.entries[query_id]
        if entry.value is None:
            context.add_error("NO_VALUE", query_id)
            value = ""
        else:
            context.active_references.append(query_id)
            try:
                value = context.render_pattern(entry.value)
            finally:
                context.active_references.pop()
    else:
        context.add_error("MISSING_REFERENCE", query_id)
        value = "{" + query_id + "}"

    return {"id": query_id, "value": value, "errors": context.errors}


def resource_from_legacy_messages(messages: Dict[str, Any]) -> ParsedResource:
    resource = ParsedResource(diagnostics=[])
    for key, pattern in messages.items():
        if isinstance(pattern, Entry):
            resource.entries[key] = pattern
        elif isinstance(pattern, str):
            try:
                ast = PatternParser(pattern, 1).parse_pattern()
            except FluentSyntaxError:
                ast = [{"t": "text", "v": pattern}]
            resource.entries[key] = Entry(key=key, line=1, value=ast)
    return resource


def format_queries(
    resource: Any,
    queries: List[Dict[str, Any]],
    locale: str = "en",
    use_isolating: bool = False,
    cardinal_rules: Optional[Dict[str, Dict[str, str]]] = None,
) -> List[Dict[str, Any]]:
    if isinstance(resource, str):
        parsed_resource = parse_resource(resource)
    elif isinstance(resource, ParsedResource):
        parsed_resource = resource
    elif isinstance(resource, dict):
        parsed_resource = resource_from_legacy_messages(resource)
    else:
        raise BadFixture("unsupported resource")

    if not isinstance(queries, list):
        raise BadFixture("queries must be a list")
    if cardinal_rules is None:
        cardinal_rules = load_cardinal_rules()

    results: List[Dict[str, Any]] = []
    for query in queries:
        if not isinstance(query, dict) or not isinstance(query.get("id"), str):
            raise BadFixture("invalid query")
        variables = query.get("vars", {}) or {}
        if not isinstance(variables, dict):
            raise BadFixture("invalid query variables")
        results.append(
            format_query(parsed_resource, query, locale, use_isolating, cardinal_rules)
        )
    return results


def replay(fixture: Any) -> Dict[str, Any]:
    spec = validate_fixture(fixture)
    resource = parse_resource(spec["resource"])
    results = format_queries(
        resource,
        spec["queries"],
        locale=spec["locale"],
        use_isolating=spec["use_isolating"],
        cardinal_rules=load_cardinal_rules(),
    )
    return {"diagnostics": resource.diagnostics, "results": results}


def load_fixture(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def cli_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path, help="path to a JSON replay fixture")
    parser.add_argument("--json", action="store_true", help="emit one-line JSON report")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = cli_args(argv)
    try:
        report = replay(load_fixture(args.fixture))
    except Exception:
        print(json.dumps({"error": {"code": "BAD_FIXTURE"}}, ensure_ascii=True))
        return 1
    print(json.dumps(report, ensure_ascii=True))
    return 0


# ---------------------------------------------------------------------------
# Backward-compatible simple one-line reader used by the initial snapshot.
# New code should use parse_resource()/replay().
# ---------------------------------------------------------------------------

LEGACY_ASSIGNMENT = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*) *= *(.*)$")
LEGACY_VARIABLE = re.compile(r"\{ *\$([A-Za-z][A-Za-z0-9_-]*) *\}")


def read_messages(resource: str) -> Dict[str, str]:
    messages: Dict[str, str] = {}
    for line in resource.splitlines():
        candidate = LEGACY_ASSIGNMENT.fullmatch(line)
        if candidate and candidate[2]:
            messages[candidate[1]] = candidate[2].rstrip()
    return messages


def message_value(
    messages: Dict[str, str], target: str, variables: Dict[str, Any]
) -> Tuple[str, List[Dict[str, str]]]:
    pattern = messages.get(target)
    if pattern is None:
        return "{" + target + "}", [{"code": "MISSING_REFERENCE", "target": target}]

    errors: List[Dict[str, str]] = []

    def variable(match: re.Match) -> str:
        name = match.group(1)
        if name not in variables:
            missing_target = "$" + name
            errors.append({"code": "MISSING_VARIABLE", "target": missing_target})
            return "{" + missing_target + "}"
        return str(variables[name])

    return LEGACY_VARIABLE.sub(variable, pattern), errors


if __name__ == "__main__":
    raise SystemExit(main())
