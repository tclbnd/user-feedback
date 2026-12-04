"""Strict lexical scanning for TOML v1.0.0 keys, scalars and values.

The module is built around :class:`TomlReader`, a small character cursor that
raises :class:`TomlError` (with a line number) on every violation.  The public
helpers :func:`parse_key_path`, :func:`parse_datetime` and :func:`parse_value`
are thin wrappers around the same scanner used by the document parser.
"""
import datetime as _dt
import re


class TomlError(ValueError):
    """Raised on malformed TOML documents or invalid case schemas."""


# A scalar leaf is always encoded as ``{"type": <kind>, "value": <str>}``.
def is_leaf_node(node):
    return (
        isinstance(node, dict)
        and set(node.keys()) == {"type", "value"}
        and isinstance(node.get("type"), str)
    )


_BARE_KEY_RE = re.compile(r"[A-Za-z0-9_-]+")

_SIMPLE_ESCAPES = {
    "b": "\b",
    "t": "\t",
    "n": "\n",
    "f": "\f",
    "r": "\r",
    '"': '"',
    "\\": "\\",
}

# --- Date / time grammar (TOML v1.0.0) -------------------------------------
_RE_DT_OFFSET = re.compile(
    r"(?P<y>\d{4})-(?P<mo>\d{2})-(?P<d>\d{2})"
    r"[Tt ](?P<H>\d{2}):(?P<M>\d{2}):(?P<S>\d{2})(?P<frac>\.\d+)?"
    r"(?P<off>Z|z|[+-]\d{2}:\d{2})"
)
_RE_DT_LOCAL = re.compile(
    r"(?P<y>\d{4})-(?P<mo>\d{2})-(?P<d>\d{2})"
    r"[Tt ](?P<H>\d{2}):(?P<M>\d{2}):(?P<S>\d{2})(?P<frac>\.\d+)?"
)
_RE_DATE = re.compile(r"(?P<y>\d{4})-(?P<mo>\d{2})-(?P<d>\d{2})")
_RE_TIME = re.compile(r"(?P<H>\d{2}):(?P<M>\d{2}):(?P<S>\d{2})(?P<frac>\.\d+)?")

_SCALAR_RUN_RE = re.compile(r"[0-9A-Za-z_+\-.]+")

_BOOL_TOKENS = {"true": "true", "false": "false"}
_SPECIAL_FLOATS = {
    "inf": "inf",
    "+inf": "inf",
    "-inf": "-inf",
    "nan": "nan",
    "+nan": "nan",
    "-nan": "nan",
}
_HEX_INT_RE = re.compile(r"0x[0-9a-fA-F]+(?:_[0-9a-fA-F]+)*\Z")
_OCT_INT_RE = re.compile(r"0o[0-7]+(?:_[0-7]+)*\Z")
_BIN_INT_RE = re.compile(r"0b[01]+(?:_[01]+)*\Z")
_DEC_INT_RE = re.compile(r"[+-]?(?:0|[1-9][0-9]*(?:_[0-9]+)*)\Z")
_FLOAT_RE = re.compile(
    r"[+-]?(?:0|[1-9][0-9]*(?:_[0-9]+)*)"
    r"(?:\.[0-9]+(?:_[0-9]+)*)?"
    r"(?:[eE][+-]?[0-9]+(?:_[0-9]+)*)?\Z"
)


def _canonical_fraction(frac):
    """``.500`` -> ``.5``; ``.000`` -> ``""`` (the dot is dropped)."""
    if not frac:
        return ""
    digits = frac[1:].rstrip("0")
    return "." + digits if digits else ""


def _valid_calendar(y, mo, d):
    try:
        _dt.date(y, mo, d)
    except ValueError as exc:
        raise TomlError(f"invalid calendar date {y:04d}-{mo:02d}-{d:02d}") from exc


def _valid_clock(H, M, S):
    if not (0 <= H <= 23 and 0 <= M <= 59 and 0 <= S <= 59):
        raise TomlError(f"invalid time {H:02d}:{M:02d}:{S:02d}")


def parse_number_token(tok):
    """Validate and canonicalize one bare scalar token."""
    if tok in _BOOL_TOKENS:
        return {"type": "bool", "value": _BOOL_TOKENS[tok]}
    if tok in _SPECIAL_FLOATS:
        return {"type": "float", "value": _SPECIAL_FLOATS[tok]}
    if _HEX_INT_RE.match(tok):
        return {"type": "integer", "value": str(int(tok.replace("_", ""), 16))}
    if _OCT_INT_RE.match(tok):
        return {"type": "integer", "value": str(int(tok.replace("_", ""), 8))}
    if _BIN_INT_RE.match(tok):
        return {"type": "integer", "value": str(int(tok.replace("_", ""), 2))}
    if _DEC_INT_RE.match(tok):
        return {"type": "integer", "value": str(int(tok.replace("_", ""), 10))}
    if _FLOAT_RE.match(tok) and ("." in tok or "e" in tok.lower()):
        try:
            return {"type": "float", "value": str(float(tok.replace("_", "")))}
        except ValueError as exc:
            raise TomlError(f"invalid float: {tok!r}") from exc
    raise TomlError(f"invalid value: {tok!r}")


class TomlReader:
    """Cursor over a TOML document with strict grammar helpers."""

    def __init__(self, text):
        if not isinstance(text, str):
            raise TomlError("toml input must be a string")
        self.text = text
        self.n = len(text)
        self.pos = 0
        self.line = 1
        # >0 while scanning the inside of an inline table (newlines forbidden).
        self.in_inline = 0

    # -- primitive cursor -------------------------------------------------
    def eof(self):
        return self.pos >= self.n

    def peek(self, offset=0):
        j = self.pos + offset
        return self.text[j] if j < self.n else ""

    def advance(self):
        ch = self.text[self.pos]
        self.pos += 1
        return ch

    def starts(self, prefix):
        return self.text.startswith(prefix, self.pos)

    def error(self, msg):
        raise TomlError(f"line {self.line}: {msg}")

    def skip_inline_ws(self):
        while self.pos < self.n and self.text[self.pos] in " \t":
            self.pos += 1

    def at_line_end(self):
        ch = self.peek()
        return ch == "\n" or ch == "\r"

    def consume_newline(self):
        """Consume ``\\n`` or ``\\r\\n`` and advance the line counter."""
        if self.in_inline > 0:
            self.error("inline table must be written on a single line")
        ch = self.peek()
        if ch == "\r":
            if self.peek(1) == "\n":
                self.pos += 2
                self.line += 1
                return
            self.error("bare carriage return is not allowed")
        if ch == "\n":
            self.pos += 1
            self.line += 1
            return
        self.error("expected a line ending")

    def consume_comment(self):
        """Consume a ``#`` comment up to (but not including) the line end."""
        self.advance()  # '#'
        while True:
            ch = self.peek()
            if ch == "" or ch == "\n" or ch == "\r":
                return
            code = ord(ch)
            if (code < 0x20 and ch != "\t") or code == 0x7F:
                self.error(f"illegal control character U+{code:04X} in comment")
            self.advance()

    def check_control(self, ch):
        code = ord(ch)
        if (code < 0x20 and ch != "\t") or code == 0x7F:
            self.error(f"illegal control character U+{code:04X}")

    # -- keys -------------------------------------------------------------
    def parse_key_path(self):
        """Parse a dotted key path at the current position.

        Returns the list of decoded key strings.  Does not consume trailing
        whitespace; the caller checks for ``=`` or ``]``.
        """
        parts = []
        while True:
            self.skip_inline_ws()
            ch = self.peek()
            if ch == '"':
                parts.append(self.parse_quoted_key('"'))
            elif ch == "'":
                parts.append(self.parse_quoted_key("'"))
            elif ch and (ch.isascii() and (ch.isalnum() or ch in "_-")):
                match = _BARE_KEY_RE.match(self.text, self.pos)
                parts.append(match.group(0))
                self.pos = match.end()
            else:
                self.error(f"invalid key at character {ch!r}")
            self.skip_inline_ws()
            if self.peek() == ".":
                self.advance()
                continue
            break
        if not parts:
            self.error("empty key path")
        return parts

    def parse_quoted_key(self, quote):
        if self.starts(quote * 3):
            self.error("multiline strings are not valid keys")
        self.advance()  # opening quote
        out = []
        while True:
            ch = self.peek()
            if ch == "":
                self.error("unterminated quoted key")
            if ch == quote:
                self.advance()
                return "".join(out)
            if ch in "\r\n":
                self.error("newline is not allowed inside a quoted key")
            if ch == "\\" and quote == '"':
                out.append(self.parse_escape())
            else:
                self.check_control(ch)
                out.append(ch)
                self.advance()

    def parse_escape(self):
        """Parse a TOML string escape starting at the backslash."""
        self.advance()  # backslash
        esc = self.peek()
        if esc in _SIMPLE_ESCAPES:
            self.advance()
            return _SIMPLE_ESCAPES[esc]
        if esc in ("u", "U"):
            width = 4 if esc == "u" else 8
            self.advance()  # u / U
            hexd = self.text[self.pos:self.pos + width]
            if len(hexd) != width or not re.fullmatch(r"[0-9a-fA-F]+", hexd):
                self.error(f"invalid \\{esc} escape (expected {width} hex digits)")
            self.pos += width
            code = int(hexd, 16)
            if 0xD800 <= code <= 0xDFFF or code > 0x10FFFF:
                self.error(f"invalid Unicode code point U+{code:04X} in escape")
            return chr(code)
        self.error(f"invalid escape sequence \\{esc if esc else '<EOF>'}")

    # -- values -----------------------------------------------------------
    def parse_value(self):
        ch = self.peek()
        if ch == '"':
            return self.parse_basic_string()
        if ch == "'":
            return self.parse_literal_string()
        if ch == "[":
            return self.parse_array()
        if ch == "{":
            return self.parse_inline_table()
        return self.parse_scalar()

    def parse_basic_string(self):
        if self.starts('"""'):
            return self.parse_multiline_basic()
        self.advance()  # opening quote
        out = []
        while True:
            ch = self.peek()
            if ch == "":
                self.error("unterminated basic string")
            if ch == '"':
                self.advance()
                return {"type": "string", "value": "".join(out)}
            if ch in "\r\n":
                self.error("single-line basic string must not contain a newline")
            if ch == "\\":
                out.append(self.parse_escape())
            else:
                self.check_control(ch)
                out.append(ch)
                self.advance()

    def parse_literal_string(self):
        if self.starts("'''"):
            return self.parse_multiline_literal()
        self.advance()  # opening quote
        out = []
        while True:
            ch = self.peek()
            if ch == "":
                self.error("unterminated literal string")
            if ch == "'":
                self.advance()
                return {"type": "string", "value": "".join(out)}
            if ch in "\r\n":
                self.error("single-line literal string must not contain a newline")
            self.check_control(ch)
            out.append(ch)
            self.advance()

    def _strip_opening_newline(self):
        """Strip the single newline immediately after a multiline opener."""
        if self.peek() == "\r" and self.peek(1) == "\n":
            self.pos += 2
            self.line += 1
        elif self.peek() == "\n":
            self.pos += 1
            self.line += 1

    def _read_content_newline(self):
        if self.peek() == "\r" and self.peek(1) == "\n":
            self.pos += 2
            self.line += 1
        else:
            self.pos += 1
            self.line += 1
        return "\n"  # normalize CRLF to LF in decoded content

    def _count_run(self, quote):
        start = self.pos
        while self.peek() == quote:
            self.pos += 1
        return self.pos - start

    def parse_multiline_basic(self):
        if self.in_inline > 0:
            self.error("multiline string is not allowed inside an inline table")
        self.pos += 3  # opening \"\"\"
        self._strip_opening_newline()
        out = []
        while True:
            ch = self.peek()
            if ch == "":
                self.error("unterminated multiline basic string")
            if ch == "\\":
                # Line-ending backslash: '\' [ \t]* newline, then all
                # spaces/tabs/newlines up to the next non-whitespace vanish.
                look = self.pos + 1
                while look < self.n and self.text[look] in " \t":
                    look += 1
                if look < self.n and self.text[look] in "\r\n":
                    self.pos = look
                    self.consume_newline()
                    while self.pos < self.n:
                        c = self.peek()
                        if c in " \t":
                            self.pos += 1
                        elif c in "\r\n":
                            self.consume_newline()
                        else:
                            break
                    continue
                out.append(self.parse_escape())
                continue
            if ch == '"':
                run = self._count_run('"')
                if run >= 3:
                    extra = run - 3
                    if extra > 2:
                        self.error("at most two quotation marks may precede the closing delimiter")
                    out.append('"' * extra)
                    return {"type": "string", "value": "".join(out)}
                out.append('"' * run)
                continue
            if ch in "\r\n":
                out.append(self._read_content_newline())
                continue
            self.check_control(ch)
            out.append(ch)
            self.advance()

    def parse_multiline_literal(self):
        if self.in_inline > 0:
            self.error("multiline string is not allowed inside an inline table")
        self.pos += 3  # opening '''
        self._strip_opening_newline()
        out = []
        while True:
            ch = self.peek()
            if ch == "":
                self.error("unterminated multiline literal string")
            if ch == "'":
                run = self._count_run("'")
                if run >= 3:
                    extra = run - 3
                    if extra > 2:
                        self.error("at most two apostrophes may precede the closing delimiter")
                    out.append("'" * extra)
                    return {"type": "string", "value": "".join(out)}
                out.append("'" * run)
                continue
            if ch in "\r\n":
                out.append(self._read_content_newline())
                continue
            self.check_control(ch)
            out.append(ch)
            self.advance()

    def _skip_array_trivia(self):
        while True:
            while self.pos < self.n and self.text[self.pos] in " \t":
                self.pos += 1
            if self.peek() == "#":
                self.consume_comment()
                continue
            ch = self.peek()
            if ch == "\n" or ch == "\r":
                self.consume_newline()
                continue
            break

    def parse_array(self):
        self.advance()  # '['
        items = []
        self._skip_array_trivia()
        if self.peek() == "]":
            self.advance()
            return items
        while True:
            if self.eof():
                self.error("unterminated array")
            if self.peek() == ",":
                self.error("empty array element")
            items.append(self.parse_value())
            self._skip_array_trivia()
            ch = self.peek()
            if ch == "]":
                self.advance()
                return items
            if ch != ",":
                self.error("expected ',' or ']' in array")
            self.advance()  # consume comma
            self._skip_array_trivia()
            if self.peek() == "]":
                self.advance()
                return items  # trailing comma is allowed
            # Loop again; a leading comma here is an empty element.

    def _inline_assign(self, table, key_path, value, sealed_ids):
        node = table
        for index, seg in enumerate(key_path):
            last = index == len(key_path) - 1
            if last:
                if seg in node:
                    raise TomlError(f"duplicate key {seg!r} in inline table")
                node[seg] = value
                return
            existing = node.get(seg)
            if existing is None and seg not in node:
                new_table = {}
                node[seg] = new_table
                node = new_table
            elif isinstance(existing, dict) and not is_leaf_node(existing):
                if id(existing) in sealed_ids:
                    raise TomlError(f"inline table {seg!r} is sealed and cannot be extended")
                node = existing
            else:
                raise TomlError(f"key path segment {seg!r} crosses a scalar or array")

    def parse_inline_table(self):
        self.advance()  # '{'
        self.in_inline += 1
        try:
            table = {}
            sealed_ids = set()
            self.skip_inline_ws()
            if self.peek() == "}":
                self.advance()
                return table
            while True:
                if self.at_line_end():
                    self.error("inline table must be written on a single line")
                key_path = self.parse_key_path()
                self.skip_inline_ws()
                if self.peek() != "=":
                    self.error("expected '=' in inline table")
                self.advance()
                self.skip_inline_ws()
                if self.at_line_end():
                    self.error("inline table must be written on a single line")
                value = self.parse_value()
                self._inline_assign(table, key_path, value, sealed_ids)
                if isinstance(value, dict) and not is_leaf_node(value):
                    sealed_ids.add(id(value))
                self.skip_inline_ws()
                ch = self.peek()
                if ch == ",":
                    self.advance()
                    self.skip_inline_ws()
                    if self.peek() == "}":
                        self.error("trailing comma is not allowed in inline table")
                    if self.at_line_end():
                        self.error("inline table must be written on a single line")
                    continue
                if ch == "}":
                    self.advance()
                    return table
                self.error("expected ',' or '}' in inline table")
        finally:
            self.in_inline -= 1

    # -- scalars: date/time and numbers ----------------------------------
    def parse_scalar(self):
        datetime_node = self._try_datetime()
        if datetime_node is not None:
            return datetime_node
        match = _SCALAR_RUN_RE.match(self.text, self.pos)
        token = match.group(0) if match else ""
        if not token:
            self.error("expected a value")
        self.pos = match.end()
        try:
            return parse_number_token(token)
        except TomlError:
            raise
        except Exception as exc:  # pragma: no cover - defensive
            self.error(f"invalid value {token!r}: {exc}")

    def _try_datetime(self):
        match = _RE_DT_OFFSET.match(self.text, self.pos)
        if match:
            return self._build_datetime(match, "datetime", with_offset=True)
        match = _RE_DT_LOCAL.match(self.text, self.pos)
        if match:
            return self._build_datetime(match, "datetime-local", with_offset=False)
        match = _RE_DATE.match(self.text, self.pos)
        if match:
            node = self._build_date(match)
            self.pos = match.end()
            return node
        match = _RE_TIME.match(self.text, self.pos)
        if match:
            node = self._build_time(match)
            self.pos = match.end()
            return node
        return None

    @staticmethod
    def _frac_canonical(frac):
        return _canonical_fraction(frac)

    def _build_datetime(self, match, kind, with_offset):
        y, mo, d = int(match.group("y")), int(match.group("mo")), int(match.group("d"))
        H, M, S = int(match.group("H")), int(match.group("M")), int(match.group("S"))
        _valid_calendar(y, mo, d)
        _valid_clock(H, M, S)
        frac = self._frac_canonical(match.group("frac"))
        value = f"{y:04d}-{mo:02d}-{d:02d}T{H:02d}:{M:02d}:{S:02d}{frac}"
        if with_offset:
            offset = match.group("off")
            if offset in ("Z", "z"):
                offset_canon = "Z"
            else:
                sign = offset[0]
                oh, om = int(offset[1:3]), int(offset[4:6])
                if not (0 <= oh <= 23 and 0 <= om <= 59):
                    self.error(f"invalid UTC offset {offset}")
                offset_canon = f"{sign}{oh:02d}:{om:02d}"
            value += offset_canon
        self.pos = match.end()
        return {"type": kind, "value": value}

    def _build_date(self, match):
        y, mo, d = int(match.group("y")), int(match.group("mo")), int(match.group("d"))
        _valid_calendar(y, mo, d)
        return {"type": "date-local",
                "value": f"{y:04d}-{mo:02d}-{d:02d}"}

    def _build_time(self, match):
        H, M, S = int(match.group("H")), int(match.group("M")), int(match.group("S"))
        _valid_clock(H, M, S)
        frac = self._frac_canonical(match.group("frac"))
        return {"type": "time-local",
                "value": f"{H:02d}:{M:02d}:{S:02d}{frac}"}


# -- Public functional API ---------------------------------------------------
def parse_key_path(raw):
    """Parse a dotted key path string into decoded key segments."""
    if not isinstance(raw, str):
        raise TomlError("key path must be a string")
    reader = TomlReader(raw.strip())
    reader.skip_inline_ws()
    parts = reader.parse_key_path()
    reader.skip_inline_ws()
    if not reader.eof():
        raise TomlError(f"unexpected trailing content in key path: {raw!r}")
    return parts


def parse_datetime(raw):
    """Parse one TOML date/time value.

    Returns a canonical typed node for the four date-time kinds, ``None`` when
    ``raw`` is not a date/time shape at all, and raises :class:`TomlError` for
    a shape that fails calendar/clock validation or has trailing junk.
    """
    if not isinstance(raw, str):
        raise TomlError("date/time input must be a string")
    reader = TomlReader(raw.strip())
    node = reader._try_datetime()
    if node is None:
        return None
    reader.skip_inline_ws()
    if not reader.eof():
        raise TomlError(f"invalid date/time value: {raw!r}")
    return node


def parse_value(raw):
    """Parse a single standalone TOML value into the typed tree shape."""
    if not isinstance(raw, str):
        raise TomlError("value input must be a string")
    reader = TomlReader(raw.strip())
    reader.skip_inline_ws()
    if reader.eof():
        raise TomlError("empty value")
    value = reader.parse_value()
    reader.skip_inline_ws()
    if reader.peek() == "#":
        reader.consume_comment()
        reader.skip_inline_ws()
    if not reader.eof():
        raise TomlError(f"unexpected trailing content in value: {raw!r}")
    return value

