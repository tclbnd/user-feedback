"""Recursive ICU MessageFormat preview engine.

The parser supports named and positional arguments, nested ``plural``,
``selectordinal`` and ``select`` choices, offsets, explicit numeric selectors,
apostrophe escaping and CLDR plural categories for the locales exposed by the
CLI.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Sequence, Tuple


class MessageError(ValueError):
    """A replayable MessageFormat diagnostic.

    ``str(exc)`` is the stable error code used by the CLI report.
    """

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


LOCALES: Tuple[str, ...] = ("en", "zh", "ru", "ar", "pl", "fr")
CHOICE_KINDS = ("plural", "select", "selectordinal")
MAX_DEPTH = 128

# Locale-specific decimal presentation.  The plural rules themselves use the
# numeric operands independently of these presentation choices.
NUMBER_STYLES: Dict[str, Tuple[str, str]] = {
    "en": (",", "."),
    "zh": (",", "."),
    "ru": ("\xa0", ","),
    "pl": ("\xa0", ","),
    "fr": (" ", ","),
    "ar": (",", "."),
}

MessageNode = Tuple[Any, ...]
Option = Tuple[str, List[MessageNode], Optional[Decimal]]


def normalize_locale(locale: Any) -> str:
    """Return the supported two-letter language code for a locale tag."""
    if not isinstance(locale, str) or not locale.strip():
        raise MessageError("UNSUPPORTED_LOCALE")
    base = locale.strip().replace("_", "-").split("-", 1)[0].lower()
    if base not in LOCALES:
        raise MessageError("UNSUPPORTED_LOCALE")
    return base


def lookup_argument(args: Any, key: str) -> Any:
    """Look up a named object key or a zero-based positional array index."""
    if isinstance(args, dict):
        if key in args:
            return args[key]
        raise MessageError("MISSING_ARGUMENT")

    if isinstance(args, (list, tuple)):
        if re.fullmatch(r"\d+", key):
            index = int(key)
            if index < len(args):
                return args[index]
        raise MessageError("MISSING_ARGUMENT")

    raise MessageError("INVALID_ARGUMENT")


def as_decimal(value: Any) -> Decimal:
    """Convert a JSON/Python numeric value to an exact Decimal."""
    if isinstance(value, bool):
        raise MessageError("INVALID_ARGUMENT")
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, float):
        number = Decimal(str(value))
    else:
        raise MessageError("INVALID_ARGUMENT")

    if not number.is_finite():
        raise MessageError("INVALID_ARGUMENT")
    return number


def format_number(value: Any, locale: str, maximum_fraction_digits: Optional[int] = None) -> str:
    """Format a number using the supported locale's decimal/grouping symbols."""
    number = as_decimal(value)
    number = number.normalize()

    sign = ""
    fixed = format(number, "f")
    if fixed.startswith("-"):
        sign = "-"
        fixed = fixed[1:]

    if "." in fixed:
        integer_part, fraction_part = fixed.split(".", 1)
    else:
        integer_part, fraction_part = fixed, ""

    if maximum_fraction_digits is not None:
        fraction_part = fraction_part[:maximum_fraction_digits]

    group_separator, decimal_separator = NUMBER_STYLES[locale]
    if group_separator and len(integer_part) > 3:
        grouped = re.sub(
            r"(\d)(?=(\d{3})+(?!\d))",
            r"\1" + group_separator,
            integer_part,
        )
    else:
        grouped = integer_part

    if fraction_part:
        return f"{sign}{grouped}{decimal_separator}{fraction_part}"
    return f"{sign}{grouped}"


def scalar_text(value: Any, locale: str) -> str:
    """Render an ordinary interpolation value."""
    if isinstance(value, str):
        return value
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, Decimal)):
        return format_number(value, locale)
    raise MessageError("INVALID_ARGUMENT")


def plural_category(locale: str, kind: str, value: Any) -> str:
    """Return the CLDR plural/ordinal keyword for ``value``.

    Only the locales advertised by this package are implemented.  The rules
    follow CLDR's integer operands (``i`` and ``v``); fractional values fall
    into ``other`` for the languages whose rules are integer-based.
    """
    number = as_decimal(value)
    locale = normalize_locale(locale)
    normalized = number.normalize()
    tuple_value = normalized.as_tuple()
    fraction_digits = max(0, -tuple_value.exponent) if tuple_value.exponent < 0 else 0

    absolute = abs(number)
    integer_part = int(absolute)
    modulo_10 = integer_part % 10
    modulo_100 = integer_part % 100
    is_integer = fraction_digits == 0

    if kind == "selectordinal":
        if locale == "en" and is_integer:
            if modulo_10 == 1 and modulo_100 != 11:
                return "one"
            if modulo_10 == 2 and modulo_100 != 12:
                return "two"
            if modulo_10 == 3 and modulo_100 != 13:
                return "few"
        if locale == "fr" and is_integer and integer_part == 1:
            return "one"
        return "other"

    if locale == "en":
        if is_integer and integer_part == 1:
            return "one"
        return "other"

    if locale == "zh":
        return "other"

    if locale == "fr":
        # CLDR French cardinal one includes numbers whose integer part is 0
        # or 1 (for example 0.5 and 1.5).
        if integer_part in (0, 1):
            return "one"
        return "other"

    if locale == "ru":
        if not is_integer:
            return "other"
        if modulo_10 == 1 and modulo_100 != 11:
            return "one"
        if modulo_10 in (2, 3, 4) and not 12 <= modulo_100 <= 14:
            return "few"
        return "many"

    if locale == "pl":
        if not is_integer:
            return "other"
        if integer_part == 1:
            return "one"
        if modulo_10 in (2, 3, 4) and not 12 <= modulo_100 <= 14:
            return "few"
        return "many"

    if locale == "ar":
        if number == 0:
            return "zero"
        if number == 1:
            return "one"
        if number == 2:
            return "two"
        if is_integer and 3 <= modulo_100 <= 10:
            return "few"
        if is_integer and 11 <= modulo_100 <= 99:
            return "many"
        return "other"

    return "other"


class Parser:
    """Recursive-descent parser for the supported MessageFormat subset."""

    def __init__(self, pattern: str):
        self.pattern = pattern
        self.pos = 0

    def skip_whitespace(self) -> None:
        while self.pos < len(self.pattern) and self.pattern[self.pos].isspace():
            self.pos += 1

    def read_apostrophe(self) -> str:
        """Implement ICU's apostrophe escaping.

        Two adjacent apostrophes become one literal apostrophe.  An
        apostrophe immediately before a brace starts a quoted literal brace
        section which ends at the next apostrophe or at end of input.  Other
        apostrophes are ordinary text, which keeps English contractions such
        as ``It's`` intact.
        """
        pattern = self.pattern
        start = self.pos

        if self.pos + 1 < len(pattern) and pattern[self.pos + 1] == "'":
            self.pos += 2
            return "'"

        if self.pos + 1 < len(pattern) and pattern[self.pos + 1] in "{}":
            scan = self.pos + 1
            while scan < len(pattern) and pattern[scan] != "'":
                scan += 1
            content = pattern[self.pos + 1:scan]
            self.pos = scan + 1 if scan < len(pattern) else len(pattern)
            return content

        self.pos += 1
        return "'"

    def parse_message(self, depth: int, stop_at_brace: bool) -> List[MessageNode]:
        nodes: List[MessageNode] = []
        pattern = self.pattern

        while self.pos < len(pattern):
            char = pattern[self.pos]

            if char == "'":
                nodes.append(("text", self.read_apostrophe()))
                continue

            if char == "}":
                if stop_at_brace:
                    self.pos += 1
                    return nodes
                raise MessageError("SYNTAX_ERROR")

            if char == "{":
                nodes.append(self.parse_argument(depth))
                continue

            start = self.pos
            while self.pos < len(pattern) and pattern[self.pos] not in "{}'#":
                self.pos += 1
            if self.pos > start:
                nodes.append(("text", pattern[start:self.pos]))

            if self.pos < len(pattern) and pattern[self.pos] == "#":
                nodes.append(("hash",))
                self.pos += 1

        return nodes

    def parse_argument(self, depth: int) -> MessageNode:
        if depth > MAX_DEPTH:
            raise MessageError("DEPTH_LIMIT")

        pattern = self.pattern
        if self.pos >= len(pattern) or pattern[self.pos] != "{":
            raise MessageError("SYNTAX_ERROR")
        self.pos += 1
        self.skip_whitespace()

        if self.pos >= len(pattern):
            raise MessageError("UNCLOSED_BRACE")
        key_match = re.match(r"[\w$]+", pattern[self.pos:], flags=re.UNICODE)
        if not key_match:
            raise MessageError("SYNTAX_ERROR")
        key = key_match.group(0)
        self.pos += len(key)
        self.skip_whitespace()

        if self.pos >= len(pattern):
            raise MessageError("UNCLOSED_BRACE")
        if pattern[self.pos] == "}":
            self.pos += 1
            return ("arg", key)

        if pattern[self.pos] != ",":
            raise MessageError("SYNTAX_ERROR")
        self.pos += 1
        self.skip_whitespace()

        kind_match = re.match(r"[A-Za-z]+", pattern[self.pos:])
        if not kind_match:
            raise MessageError("SYNTAX_ERROR")
        kind = kind_match.group(0)
        self.pos += len(kind)
        self.skip_whitespace()

        if kind not in CHOICE_KINDS:
            # The advertised preview subset consists of plain placeholders and
            # the three choice forms.  Other MessageFormat argument styles are
            # not part of this replay contract.
            raise MessageError("SYNTAX_ERROR")

        if self.pos >= len(pattern) or pattern[self.pos] != ",":
            raise MessageError("SYNTAX_ERROR")
        self.pos += 1
        self.skip_whitespace()

        options: List[Option] = []
        selectors = set()
        offset: Optional[Decimal] = None

        while True:
            self.skip_whitespace()
            if self.pos >= len(pattern):
                raise MessageError("UNCLOSED_BRACE")

            if pattern[self.pos] == "}":
                self.pos += 1
                break

            token_match = re.match(r"[^\s,{}]+", pattern[self.pos:])
            if not token_match:
                raise MessageError("SYNTAX_ERROR")
            token = token_match.group(0)
            self.pos += len(token)
            self.skip_whitespace()

            if token == "offset" and self.pos < len(pattern) and pattern[self.pos] == ":":
                self.pos += 1
                self.skip_whitespace()
                offset_match = re.match(
                    r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?",
                    pattern[self.pos:],
                )
                if not offset_match:
                    raise MessageError("INVALID_OFFSET")
                try:
                    offset = Decimal(offset_match.group(0))
                except InvalidOperation as exc:
                    raise MessageError("INVALID_OFFSET") from exc
                if not offset.is_finite() or offset < 0:
                    raise MessageError("INVALID_OFFSET")
                self.pos += len(offset_match.group(0))
                self.skip_whitespace()
                if self.pos < len(pattern) and pattern[self.pos] == ",":
                    self.pos += 1
                continue

            if token.startswith("offset:"):
                try:
                    offset = Decimal(token.split(":", 1)[1])
                except InvalidOperation as exc:
                    raise MessageError("INVALID_OFFSET") from exc
                if not offset.is_finite() or offset < 0:
                    raise MessageError("INVALID_OFFSET")
                if self.pos < len(pattern) and pattern[self.pos] == ",":
                    self.pos += 1
                continue

            selector = token
            if selector in selectors:
                raise MessageError("DUPLICATE_SELECTOR")
            selectors.add(selector)

            if self.pos >= len(pattern) or pattern[self.pos] != "{":
                raise MessageError("SYNTAX_ERROR")
            self.pos += 1
            body = self.parse_message(depth + 1, stop_at_brace=True)

            explicit: Optional[Decimal] = None
            if selector.startswith("="):
                try:
                    explicit = Decimal(selector[1:])
                except InvalidOperation as exc:
                    raise MessageError("SYNTAX_ERROR") from exc
                if not explicit.is_finite():
                    raise MessageError("SYNTAX_ERROR")

            options.append((selector, body, explicit))

        if "other" not in selectors:
            raise MessageError("MISSING_OTHER")

        return ("choice", key, kind, offset, options)


class Renderer:
    def __init__(self, args: Any, locale: str):
        self.args = args
        self.locale = locale

    def render_nodes(self, nodes: Sequence[MessageNode], hash_value: Optional[Decimal]) -> str:
        output: List[str] = []
        for node in nodes:
            node_type = node[0]
            if node_type == "text":
                output.append(node[1])
            elif node_type == "hash":
                output.append(self.render_hash(hash_value))
            elif node_type == "arg":
                output.append(self.render_argument(node))
            elif node_type == "choice":
                output.append(self.render_choice(node, hash_value))
            else:  # pragma: no cover - parser only produces known nodes
                raise MessageError("SYNTAX_ERROR")
        return "".join(output)

    def render_hash(self, hash_value: Optional[Decimal]) -> str:
        if hash_value is None:
            return "#"
        return format_number(hash_value, self.locale)

    def render_argument(self, node: MessageNode) -> str:
        key = node[1]
        value = lookup_argument(self.args, key)
        format_kind = node[2] if len(node) > 2 else None

        if format_kind == "number":
            style = node[3] if len(node) > 3 else ""
            if style == "integer":
                return format_number(as_decimal(value), self.locale, maximum_fraction_digits=0)
            return format_number(value, self.locale)

        return scalar_text(value, self.locale)

    def render_choice(self, node: MessageNode, inherited_hash: Optional[Decimal]) -> str:
        _, key, kind, offset, options = node
        value = lookup_argument(self.args, key)

        if kind == "select":
            if not isinstance(value, str):
                raise MessageError("INVALID_ARGUMENT")
            selected = self.select_option(options, value)
            # A select branch does not define a number, but an outer plural
            # marker remains the nearest numeric context for nested # nodes.
            return self.render_nodes(selected[1], inherited_hash)

        number = as_decimal(value)
        effective = number - offset if offset is not None else number

        # Explicit ``=value`` selectors match the original argument value.
        # The offset is applied to CLDR category selection and to ``#``.
        for selector, body, explicit in options:
            if explicit is not None and number == explicit:
                return self.render_nodes(body, effective)

        category = plural_category(self.locale, kind, effective)
        selected = self.select_option(options, category)
        return self.render_nodes(selected[1], effective)

    @staticmethod
    def select_option(options: Sequence[Option], selector: str) -> Option:
        for option in options:
            if option[0] == selector:
                return option
        for option in options:
            if option[0] == "other":
                return option
        raise MessageError("MISSING_OTHER")


def format_message(pattern: str, args: Any, locale: str = "en") -> str:
    """Parse and render a MessageFormat template."""
    if not isinstance(pattern, str):
        raise MessageError("SYNTAX_ERROR")
    resolved_locale = normalize_locale(locale)
    parser = Parser(pattern)
    nodes = parser.parse_message(0, stop_at_brace=False)
    renderer = Renderer(args, resolved_locale)
    return renderer.render_nodes(nodes, None)


def render(pattern: str, args: Any, locale: str = "en") -> str:
    """Backward-compatible functional entry point."""
    return format_message(pattern, args, locale)


def evaluate(case: Dict[str, Any], locale: str = "en") -> str:
    """Evaluate one replay case using its optional per-case locale."""
    case_locale = case.get("locale", locale)
    return format_message(case["pattern"], case["args"], case_locale)
