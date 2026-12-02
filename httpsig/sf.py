"""Minimal RFC 8941 (Structured Field Values for HTTP) parser and serializer.

Only the subset needed by RFC 9421 signature verification is implemented, but
the grammar is handled faithfully: dictionaries, lists, inner lists, items with
parameters, integers, decimals, strings (with escapes), tokens, byte sequences
and booleans.  Parsing is strict enough to reject malformed field values and
the serializer emits canonical RFC 8941 wire formatting (single spaces, no
redundant OWS, ``True`` parameters rendered as bare ``;key``).
"""

import base64 as _base64

__all__ = [
    "SFError",
    "SFToken",
    "SFDecimal",
    "SFItem",
    "SFInnerList",
    "SFDict",
    "SFList",
    "parse_dictionary",
    "parse_list",
    "parse_item",
    "parse_field",
    "serialize",
    "serialize_item",
]


class SFError(ValueError):
    """Raised when a Structured Field value cannot be parsed."""


class SFToken(str):
    """A Structured Field token (serialized without quotes)."""


class SFDecimal:
    """A Structured Field decimal, kept as its canonical textual value."""

    __slots__ = ("text",)

    def __init__(self, text):
        self.text = text

    def __repr__(self):
        return "SFDecimal(%r)" % self.text

    def __eq__(self, other):
        return isinstance(other, SFDecimal) and other.text == self.text


class SFItem:
    """A bare item together with its parameters (ordered)."""

    __slots__ = ("value", "params")

    def __init__(self, value, params=None):
        self.value = value
        self.params = dict(params or {})


class SFInnerList:
    """An inner list ``(item item ...)``; parameters live on the enclosing item."""

    __slots__ = ("items",)

    def __init__(self, items=None):
        self.items = list(items or [])


class SFDict:
    """A Structured Field dictionary (ordered members)."""

    __slots__ = ("members",)

    def __init__(self, members=None):
        self.members = list(members or [])

    def get(self, key, default=None):
        for k, item in self.members:
            if k == key:
                return item
        return default


class SFList:
    """A Structured Field list (comma separated items)."""

    __slots__ = ("items",)

    def __init__(self, items=None):
        self.items = list(items or [])


_TOKEN_CHARS = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789:/.-_%*"
)
_KEY_START = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ*")
# Subsequent key characters: lcalpha / DIGIT / "_" / "-" / "." / "*".
_KEY_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789_-.*")


class _Parser:
    def __init__(self, text):
        if not isinstance(text, str):
            raise SFError("structured field value must be a string")
        self.text = text
        self.i = 0
        self.n = len(text)

    def eof(self):
        return self.i >= self.n

    def peek(self):
        return self.text[self.i] if self.i < self.n else ""

    def take(self):
        ch = self.text[self.i]
        self.i += 1
        return ch

    def expect(self, ch):
        if self.peek() != ch:
            raise SFError(
                "expected %r at position %d in %r" % (ch, self.i, self.text[:80])
            )
        self.i += 1

    def skip_ows(self):
        while self.peek() in (" ", "\t"):
            self.i += 1

    def parse_key(self):
        start = self.i
        ch = self.peek()
        if ch not in _KEY_START:
            raise SFError("expected structured field key at position %d" % self.i)
        self.i += 1
        while self.peek() in _KEY_CHARS:
            self.i += 1
        return self.text[start:self.i]

    def parse_params(self):
        params = {}
        while self.peek() == ";":
            self.i += 1  # consume ';'
            key = self.parse_key()
            if self.peek() == "=":
                self.i += 1
                params[key] = self.parse_bare_item()
            else:
                # A parameter without an explicit value is Boolean True.
                params[key] = True
        return params

    def parse_string(self):
        self.expect('"')
        out = []
        while True:
            ch = self.peek()
            if ch == "":
                raise SFError("unterminated string in structured field")
            if ch == '"':
                self.i += 1
                return "".join(out)
            if ch == "\\":
                self.i += 1
                esc = self.take()
                if esc not in ('"', "\\"):
                    raise SFError("invalid string escape \\%s" % esc)
                out.append(esc)
                continue
            if ord(ch) < 0x20 or ord(ch) > 0x7E:
                raise SFError("invalid character in structured field string")
            out.append(self.take())

    def parse_byte_sequence(self):
        self.expect(":")
        start = self.i
        while self.peek() not in ("", ":"):
            self.i += 1
        raw = self.text[start:self.i]
        self.expect(":")
        if not raw or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=" for c in raw):
            raise SFError("invalid byte sequence in structured field")
        try:
            return _base64.b64decode(raw, validate=True)
        except Exception as exc:  # binascii.Error / ValueError
            raise SFError("invalid base64 byte sequence: %s" % exc) from exc

    def parse_boolean(self):
        self.expect("?")
        ch = self.take()
        if ch == "1":
            return True
        if ch == "0":
            return False
        raise SFError("invalid boolean at position %d" % self.i)

    def parse_number(self):
        start = self.i
        if self.peek() == "-":
            self.i += 1
        digits = 0
        while "0" <= self.peek() <= "9":
            self.i += 1
            digits += 1
        if digits == 0:
            raise SFError("expected number at position %d" % self.i)
        is_decimal = False
        if self.peek() == ".":
            is_decimal = True
            self.i += 1
            frac = 0
            while "0" <= self.peek() <= "9":
                self.i += 1
                frac += 1
            if frac == 0 or frac > 3:
                raise SFError("invalid decimal fraction at position %d" % self.i)
        token = self.text[start:self.i]
        if is_decimal:
            return SFDecimal(token)
        return int(token)

    def parse_token(self):
        start = self.i
        while self.peek() in _TOKEN_CHARS:
            self.i += 1
        if self.i == start:
            raise SFError("expected token at position %d" % self.i)
        return SFToken(self.text[start:self.i])

    def parse_inner_list(self):
        self.expect("(")
        self.skip_ows()
        items = []
        if self.peek() != ")":
            while True:
                items.append(self.parse_item())
                # Separators inside an inner list are spaces; be lenient.
                self.skip_ows()
                if self.peek() == ")":
                    break
                if self.eof():
                    raise SFError("unterminated inner list")
        self.expect(")")
        return SFInnerList(items)

    def parse_bare_item(self):
        ch = self.peek()
        if ch == '"':
            return self.parse_string()
        if ch == ":":
            return self.parse_byte_sequence()
        if ch == "?":
            return self.parse_boolean()
        if ch == "(":
            return self.parse_inner_list()
        if ch == "-" or "0" <= ch <= "9":
            return self.parse_number()
        if ch in _KEY_START:
            return self.parse_token()
        raise SFError("unexpected character %r at position %d" % (ch, self.i))

    def parse_item(self):
        value = self.parse_bare_item()
        params = self.parse_params()
        return SFItem(value, params)


def parse_dictionary(text):
    """Parse an RFC 8941 Dictionary field value."""
    p = _Parser(text)
    p.skip_ows()
    members = []
    if not p.eof():
        while True:
            key = p.parse_key()
            if p.peek() != "=":
                raise SFError("dictionary member %r missing '='" % key)
            p.take()
            members.append((key, p.parse_item()))
            p.skip_ows()
            if p.peek() == ",":
                p.take()
                p.skip_ows()
                if p.eof():
                    raise SFError("trailing comma in structured field dictionary")
                continue
            break
    p.skip_ows()
    if not p.eof():
        raise SFError("trailing characters at position %d" % p.i)
    return SFDict(members)


def parse_list(text):
    """Parse an RFC 8941 List field value (also handles a single Item)."""
    p = _Parser(text)
    p.skip_ows()
    items = []
    if not p.eof():
        while True:
            items.append(p.parse_item())
            p.skip_ows()
            if p.peek() == ",":
                p.take()
                p.skip_ows()
                if p.eof():
                    raise SFError("trailing comma in structured field list")
                continue
            break
    p.skip_ows()
    if not p.eof():
        raise SFError("trailing characters at position %d" % p.i)
    return SFList(items)


def parse_item(text):
    """Parse a single RFC 8941 Item field value."""
    p = _Parser(text)
    p.skip_ows()
    item = p.parse_item()
    p.skip_ows()
    if not p.eof():
        raise SFError("trailing characters at position %d" % p.i)
    return item


def parse_field(text):
    """Parse a Structured Field whose top-level type is not known in advance.

    A leading ``key=`` marks a Dictionary; otherwise the value is parsed as a
    List (a single Item serializes identically to a one-element List).
    """
    stripped = text.lstrip(" \t")
    probe = _Parser(stripped)
    try:
        probe.parse_key()
        is_dict = probe.peek() == "="
    except SFError:
        is_dict = False
    if is_dict:
        return parse_dictionary(text)
    return parse_list(text)


def _serialize_bare(value):
    if isinstance(value, bool):  # must precede int
        return "?1" if value else "?0"
    if isinstance(value, SFToken):
        return str(value)
    if isinstance(value, SFDecimal):
        return value.text
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        text = ("%.3f" % value).rstrip("0").rstrip(".")
        return text if text else "0"
    if isinstance(value, str):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if isinstance(value, bytes):
        return ":" + _base64.b64encode(value).decode("ascii") + ":"
    if isinstance(value, SFInnerList):
        body = " ".join(serialize_item(item) for item in value.items)
        return "(" + body + ")"
    raise SFError("cannot serialize value of type %r" % type(value).__name__)


def serialize_params(params):
    out = []
    for key, value in params.items():
        out.append(";" + key)
        # Boolean True is rendered as a bare parameter key (RFC 8941).
        if value is not True:
            out.append("=" + _serialize_bare(value))
    return "".join(out)


def serialize_item(item):
    """Serialize an SFItem (bare value plus its parameters)."""
    return _serialize_bare(item.value) + serialize_params(item.params)


def serialize(value):
    """Canonically serialize a parsed Structured Field value."""
    if isinstance(value, SFDict):
        parts = []
        for key, item in value.members:
            parts.append(key + "=" + serialize_item(item))
        return ", ".join(parts)
    if isinstance(value, SFList):
        return ", ".join(serialize_item(item) for item in value.items)
    if isinstance(value, SFItem):
        return serialize_item(value)
    if isinstance(value, SFInnerList):
        return _serialize_bare(value)
    return _serialize_bare(value)
