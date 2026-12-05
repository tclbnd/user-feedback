"""Strict OpenMetrics 1.0 text exposition parsing primitives.

This module only knows the low-level ABNF grammar of the OpenMetrics 1.0
text exposition format:

* metric / label names
* quoted label sets (with ``\\\\``, ``\\n`` and ``\\"`` escape sequences)
* floating point values (including ``NaN`` / ``+Inf`` / ``-Inf``)
* millisecond timestamps (digits only, finite)

Family level semantics live in :mod:`ometric.validator`.
"""

import math
import re

__all__ = [
    "MetricSchemaError",
    "MetricParseError",
    "FAMILY_TYPES",
    "TYPE_SUFFIXES",
    "METRIC_NAME_HEAD",
    "METRIC_NAME_RE",
    "LABEL_NAME_RE",
    "UNIT_TEXT_RE",
    "NUMBER_RE",
    "parse_value",
    "parse_timestamp",
    "parse_label_set",
    "parse_help_text",
    "is_valid_metric_name",
    "strip_type_suffixes",
]


class MetricSchemaError(ValueError):
    """Raised when a test-case object violates the CLI JSON schema."""


class MetricParseError(ValueError):
    """Raised on an OpenMetrics syntax or semantic violation.

    ``code`` is one of the stable error codes documented in the README.
    """

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# Grammar constants (OpenMetrics 1.0 ABNF)
# ---------------------------------------------------------------------------

FAMILY_TYPES = frozenset(
    {
        "unknown",
        "gauge",
        "counter",
        "histogram",
        "gaugehistogram",
        "stateset",
        "info",
        "summary",
    }
)

# Suffixes that the specification attaches to a family base name.  Ordered
# longest-first so that ``foo_total_created`` strips as a whole first.
TYPE_SUFFIXES = (
    "_total_created",
    "_bucket",
    "_gcount",
    "_gsum",
    "_count",
    "_sum",
    "_info",
    "_total",
    "_created",
    "_min",
    "_max",
)

METRIC_NAME_HEAD = re.compile(r"[A-Za-z_:][A-Za-z0-9_:]*")
METRIC_NAME_RE = re.compile(r"[A-Za-z_:][A-Za-z0-9_:]*\Z")
LABEL_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
UNIT_TEXT_RE = re.compile(r"[A-Za-z0-9_:\-]+\Z")

# number = [ sign ] ( integer [ "." fraction ] | "." fraction ) [ exponent ]
_NUMBER_CORE = r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
NUMBER_RE = re.compile(r"[+-]?" + _NUMBER_CORE + r"\Z")
_TIMESTAMP_RE = re.compile(r"\d+\Z")
_ESCAPES = {"\\": "\\", '"': '"', "n": "\n"}


def is_valid_metric_name(name):
    """Return ``True`` when *name* matches the metric-name ABNF rule."""
    return bool(name) and METRIC_NAME_RE.match(name) is not None


def _is_control_char(ch):
    """Control characters (and DEL) are forbidden in quoted text."""
    code = ord(ch)
    return code < 0x20 or code == 0x7F


def parse_value(token):
    """Parse an OpenMetrics numeric sample value.

    Accepts integers, decimals (``1.`` / ``.5``), scientific notation and
    the special tokens ``NaN``, ``Inf``, ``+Inf`` and ``-Inf``.  Anything
    else is a :class:`MetricParseError` with ``SYNTAX_ERROR``.
    """
    if token == "NaN":
        return math.nan
    if token in ("Inf", "+Inf"):
        return math.inf
    if token == "-Inf":
        return -math.inf
    if NUMBER_RE.match(token):
        return float(token)
    raise MetricParseError("SYNTAX_ERROR", f"invalid numeric value: {token!r}")


def parse_timestamp(token):
    """Parse an OpenMetrics timestamp: a non-empty run of ASCII digits."""
    if not token or _TIMESTAMP_RE.match(token) is None:
        raise MetricParseError(
            "INVALID_TIMESTAMP", f"timestamp must be millisecond digits: {token!r}"
        )
    return float(int(token))


def parse_label_set(text, pos):
    """Parse a ``label-set`` starting at ``text[pos] == '{'``.

    Returns ``(labels_dict, next_pos)``.  Label insertion order is
    preserved, duplicate labels raise ``DUPLICATE_LABEL``, dangling commas
    and malformed quoting raise ``SYNTAX_ERROR`` and unknown backslash
    escapes raise ``INVALID_ESCAPE``.
    """
    if pos >= len(text) or text[pos] != "{":
        raise MetricParseError("SYNTAX_ERROR", "expected label set")
    pos += 1
    labels = {}
    n = len(text)

    if pos < n and text[pos] == "}":
        return labels, pos + 1

    while True:
        match = LABEL_NAME_RE.match(text, pos)
        if not match or match.start() != pos:
            raise MetricParseError("SYNTAX_ERROR", "invalid label name")
        name = match.group(0)
        pos = match.end()

        if pos >= n or text[pos] != "=":
            raise MetricParseError("SYNTAX_ERROR", "expected '=' after label name")
        pos += 1
        if pos >= n or text[pos] != '"':
            raise MetricParseError("SYNTAX_ERROR", "expected quoted label value")
        pos += 1

        chars = []
        closed = False
        while pos < n:
            ch = text[pos]
            if ch == '"':
                closed = True
                pos += 1
                break
            if ch == "\\":
                if pos + 1 >= n:
                    raise MetricParseError(
                        "INVALID_ESCAPE", "dangling backslash in label value"
                    )
                nxt = text[pos + 1]
                if nxt not in _ESCAPES:
                    raise MetricParseError(
                        "INVALID_ESCAPE", f"invalid escape sequence: \\{nxt}"
                    )
                chars.append(_ESCAPES[nxt])
                pos += 2
                continue
            if _is_control_char(ch):
                raise MetricParseError(
                    "SYNTAX_ERROR", "control character in label value"
                )
            chars.append(ch)
            pos += 1
        if not closed:
            raise MetricParseError("SYNTAX_ERROR", "unterminated label value")

        if name in labels:
            raise MetricParseError("DUPLICATE_LABEL", f"duplicate label: {name}")
        labels[name] = "".join(chars)

        if pos >= n:
            raise MetricParseError("SYNTAX_ERROR", "unterminated label set")
        if text[pos] == ",":
            pos += 1
            if pos >= n or text[pos] == "}":
                raise MetricParseError(
                    "SYNTAX_ERROR", "dangling comma in label set"
                )
            continue
        if text[pos] == "}":
            return labels, pos + 1
        raise MetricParseError(
            "SYNTAX_ERROR", "expected ',' or '}' in label set"
        )


def parse_help_text(text):
    """Validate and unescape a ``# HELP`` payload.

    Escapes mirror :func:`parse_label_set`; a stray backslash yields
    ``INVALID_ESCAPE`` and a control character yields ``SYNTAX_ERROR``.
    """
    chars = []
    pos = 0
    n = len(text)
    while pos < n:
        ch = text[pos]
        if ch == "\\":
            if pos + 1 >= n:
                raise MetricParseError(
                    "INVALID_ESCAPE", "dangling backslash in help text"
                )
            nxt = text[pos + 1]
            if nxt not in _ESCAPES:
                raise MetricParseError(
                    "INVALID_ESCAPE", f"invalid escape sequence: \\{nxt}"
                )
            chars.append(_ESCAPES[nxt])
            pos += 2
            continue
        if _is_control_char(ch):
            raise MetricParseError("SYNTAX_ERROR", "control character in help text")
        chars.append(ch)
        pos += 1
    return "".join(chars)


def strip_type_suffixes(name):
    """Remove every OpenMetrics type-specific suffix from *name*.

    For example ``rpc_duration_seconds_bucket`` -> ``rpc_duration_seconds``
    and ``jobs_total_created`` -> ``jobs``.
    """
    changed = True
    while changed:
        changed = False
        for suffix in TYPE_SUFFIXES:
            if name.endswith(suffix) and name != suffix:
                name = name[: -len(suffix)]
                changed = True
                break
    return name
