"""YAML 1.2 Core Schema scalar resolution and quoted-scalar decoding.

Only the Core Schema boolean/null literals are recognised.  In particular the
YAML 1.1 words ``yes``/``no``/``on``/``off`` (and ``y``/``n``) are plain
strings, which avoids the field-type drift described in the incident report.
"""
import math
import re


class YamlSchemaError(ValueError):
    """Raised on invalid input case schema."""


class YamlParseError(ValueError):
    """Raised on YAML syntax or semantic errors."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# --- YAML 1.2 Core Schema resolution tables ---------------------------------

_TRUE = {"true", "True", "TRUE"}
_FALSE = {"false", "False", "FALSE"}
_NULL = {"", "null", "Null", "NULL", "~"}

_INT_DEC_RE = re.compile(r"^[-+]?[0-9]+$")
_INT_OCT_RE = re.compile(r"^[-+]?0o[0-7]+$")
_INT_HEX_RE = re.compile(r"^[-+]?0x[0-9a-fA-F]+$")
_FLOAT_RE = re.compile(
    r"^[-+]?(\.[0-9]+|[0-9]+(\.[0-9]*)?)([eE][-+]?[0-9]+)?$"
)
# Core Schema non-finite float literals (the README lists the canonical set;
# the family regex also accepts the remaining case combinations).
_NON_FINITE_RE = re.compile(r"^[-+]?\.(inf|Inf|INF)$|^\.(nan|NaN|NAN)$")

_DOUBLE_ESCAPES = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "0": "\0",
}


def _signed_digits(text, prefix_len, base):
    """Parse an integer literal that may carry a leading sign and prefix."""
    sign = -1 if text[0] == "-" else 1
    body = text
    if body[0] in "+-":
        body = body[1:]
    if prefix_len:
        body = body[prefix_len:]
    return sign * int(body, base)


def decode_single_quoted(inner):
    """Decode the inner content of a single-quoted scalar (``''`` -> ``'``)."""
    return inner.replace("''", "'")


def decode_double_quoted(inner):
    """Decode double-quoted escapes, including ``\\uXXXX``."""
    out = []
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch != "\\" or i + 1 >= n:
            out.append(ch)
            i += 1
            continue
        esc = inner[i + 1]
        if esc in _DOUBLE_ESCAPES:
            out.append(_DOUBLE_ESCAPES[esc])
            i += 2
        elif esc == "u":
            hexs = inner[i + 2:i + 6]
            if len(hexs) != 4 or not re.fullmatch(r"[0-9a-fA-F]{4}", hexs):
                raise YamlParseError(
                    "SYNTAX_ERROR", f"invalid \\u escape in double-quoted scalar: \\u{hexs}"
                )
            out.append(chr(int(hexs, 16)))
            i += 6
        elif esc == "\n":
            # Escaped line break: line continuation folds the break away.
            i += 2
        else:
            raise YamlParseError(
                "SYNTAX_ERROR", f"unsupported escape sequence \\{esc!r} in double-quoted scalar"
            )
    return "".join(out)


def resolve_plain(text):
    """Resolve an unquoted plain scalar token to a Python value.

    Raises :class:`YamlParseError` with ``NON_FINITE_FLOAT`` for rejected
    non-finite float literals.  Anything not matching a Core type stays a
    ``str``.
    """
    s = text.strip()
    if s in _NULL:
        return None
    if s in _TRUE:
        return True
    if s in _FALSE:
        return False
    if _NON_FINITE_RE.match(s):
        raise YamlParseError(
            "NON_FINITE_FLOAT", f"non-finite YAML float literal is not allowed: {s!r}"
        )
    if _INT_DEC_RE.fullmatch(s):
        # Base 10 only: "010" is the decimal integer 10 (unlike YAML 1.1 octal).
        return int(s, 10)
    if _INT_OCT_RE.fullmatch(s):
        return _signed_digits(s, 2, 8)
    if _INT_HEX_RE.fullmatch(s):
        return _signed_digits(s, 2, 16)
    if _FLOAT_RE.fullmatch(s) and ("." in s or "e" in s or "E" in s):
        value = float(s)
        if not math.isfinite(value):
            # Overflow (e.g. 1e999) resolves to infinity; the schema only
            # accepts finite floats and the CLI serialises with allow_nan=False.
            raise YamlParseError(
                "NON_FINITE_FLOAT", f"float literal overflows to a non-finite value: {s!r}"
            )
        return value
    return s


# Backwards-compatible alias for the old prototype entry point.
def parse_plain_scalar(text):
    return resolve_plain(text)

