"""RFC 8941 / RFC 9651 Structured Field Values codec."""
import base64
import binascii
import re
import string
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN

VALID_FIELD_TYPES = frozenset(("list", "dictionary", "item"))

INT_MIN = -999999999999999
INT_MAX = 999999999999999
DECIMAL_LIMIT = Decimal("999999999999.999")

_KEY_START = frozenset(string.ascii_lowercase + "*")
_KEY_CHARS = frozenset(string.ascii_lowercase + string.digits + "_-.*")
_TOKEN_START = frozenset(string.ascii_letters + "*")
_TOKEN_CHARS = frozenset(
    string.ascii_letters + string.digits + "!#$%&'*+-.^_`|~:/"
)
_B64_CHARS = frozenset(string.ascii_letters + string.digits + "+/=")
_LOWER_HEX = frozenset("0123456789abcdef")

_KEY_RE = re.compile(r"[a-z*][a-z0-9_.*-]*\Z")
_TOKEN_RE = re.compile(r"[A-Za-z*][A-Za-z0-9!#$%&'*+\-.^_`|~:/]*\Z")
_B64_RE = re.compile(r"[A-Za-z0-9+/]*={0,2}\Z")


class SfvError(ValueError):
    """Raised on structured field parsing or serialization errors."""


def _format_decimal(value):
    """Round a numeric value to 3 fractional digits (half to even) and format it."""
    if isinstance(value, bool):
        raise SfvError("boolean is not a decimal")
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise SfvError(f"invalid decimal: {value!r}") from exc
    if not dec.is_finite():
        raise SfvError(f"invalid decimal: {value!r}")
    try:
        dec = dec.quantize(Decimal("0.001"), rounding=ROUND_HALF_EVEN)
    except InvalidOperation as exc:
        raise SfvError(f"decimal out of range: {value!r}") from exc
    if abs(dec) > DECIMAL_LIMIT:
        raise SfvError(f"decimal out of range: {value!r}")
    text = format(dec, "f")
    if "." in text:
        text = text.rstrip("0")
        if text.endswith("."):
            text += "0"
    if text in ("-0.0", "-0", ""):
        text = "0.0"
    return text


def _validate_key(key):
    if not isinstance(key, str) or not _KEY_RE.match(key):
        raise SfvError(f"invalid key: {key!r}")


def _validate_token(token):
    if not isinstance(token, str) or not _TOKEN_RE.match(token):
        raise SfvError(f"invalid token: {token!r}")


def _validate_base64(payload):
    if not isinstance(payload, str):
        raise SfvError("binary value must be a str")
    if len(payload) % 4 != 0 or not _B64_RE.match(payload):
        raise SfvError(f"invalid base64: {payload!r}")
    try:
        data = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SfvError(f"invalid base64: {payload!r}") from exc
    if base64.b64encode(data).decode("ascii") != payload:
        raise SfvError(f"non-canonical base64: {payload!r}")


def _dedupe_pairs(pairs):
    """Overwrite duplicate keys in place, keeping first-seen order."""
    out = []
    index = {}
    for key, value in pairs:
        if key in index:
            out[index[key]][1] = value
        else:
            index[key] = len(out)
            out.append([key, value])
    return out


class _Parser:
    """Cursor-based RFC 8941 / RFC 9651 parser."""

    def __init__(self, text):
        self.text = text
        self.pos = 0

    def peek(self):
        return self.text[self.pos] if self.pos < len(self.text) else ""

    def eof(self):
        return self.pos >= len(self.text)

    def fail(self, message):
        raise SfvError(f"{message} at offset {self.pos}")

    def skip_sp(self):
        start = self.pos
        while self.peek() == " ":
            self.pos += 1
        return self.text[start:self.pos]

    def skip_ows(self):
        start = self.pos
        while self.peek() in (" ", "\t"):
            self.pos += 1
        return self.text[start:self.pos]

    def parse_bare_item(self):
        char = self.peek()
        if char == "":
            self.fail("empty bare item")
        if char == '"':
            return self.parse_string()
        if char == ":":
            return self.parse_binary()
        if char == "?":
            return self.parse_boolean()
        if char == "@":
            return self.parse_date()
        if char == "%":
            return self.parse_display_string()
        if char == "-" or char.isdigit():
            return self.parse_number()
        if char in _TOKEN_START:
            return self.parse_token()
        self.fail(f"unexpected character {char!r}")

    def parse_number(self):
        negative = False
        if self.peek() == "-":
            negative = True
            self.pos += 1
        if not self.peek().isdigit():
            self.fail("invalid number")
        digits_start = self.pos
        while self.peek().isdigit():
            self.pos += 1
        int_digits = self.text[digits_start:self.pos]
        if self.peek() == ".":
            self.pos += 1
            frac_start = self.pos
            while self.peek().isdigit():
                self.pos += 1
            frac_digits = self.text[frac_start:self.pos]
            if len(int_digits) > 12 or not 1 <= len(frac_digits) <= 3:
                self.fail("invalid decimal")
            value = Decimal(f"{'-' if negative else ''}{int_digits}.{frac_digits}")
            if abs(value) > DECIMAL_LIMIT:
                self.fail("decimal out of range")
            return {"type": "decimal", "value": _format_decimal(value)}
        if len(int_digits) > 15:
            self.fail("integer out of range")
        value = -int(int_digits) if negative else int(int_digits)
        if not INT_MIN <= value <= INT_MAX:
            self.fail("integer out of range")
        return {"type": "integer", "value": value}

    def parse_string(self):
        assert self.peek() == '"'
        self.pos += 1
        out = []
        while True:
            if self.eof():
                self.fail("unterminated string")
            char = self.peek()
            if char == "\\":
                self.pos += 1
                if self.eof():
                    self.fail("unterminated string escape")
                escaped = self.peek()
                if escaped not in ('"', "\\"):
                    self.fail("invalid string escape")
                out.append(escaped)
                self.pos += 1
            elif char == '"':
                self.pos += 1
                return {"type": "string", "value": "".join(out)}
            elif "\x20" <= char <= "\x7e":
                out.append(char)
                self.pos += 1
            else:
                self.fail("invalid string character")

    def parse_token(self):
        start = self.pos
        self.pos += 1
        while self.peek() and self.peek() in _TOKEN_CHARS:
            self.pos += 1
        return {"type": "token", "value": self.text[start:self.pos]}

    def parse_binary(self):
        assert self.peek() == ":"
        self.pos += 1
        start = self.pos
        while not self.eof() and self.peek() != ":":
            if self.peek() not in _B64_CHARS:
                self.fail("invalid base64 character")
            self.pos += 1
        if self.eof():
            self.fail("unterminated binary")
        payload = self.text[start:self.pos]
        self.pos += 1
        _validate_base64(payload)
        return {"type": "binary", "value": payload}

    def parse_boolean(self):
        assert self.peek() == "?"
        self.pos += 1
        char = self.peek()
        if char not in ("0", "1"):
            self.fail("invalid boolean")
        self.pos += 1
        return {"type": "boolean", "value": char == "1"}

    def parse_date(self):
        assert self.peek() == "@"
        self.pos += 1
        negative = False
        if self.peek() == "-":
            negative = True
            self.pos += 1
        if not self.peek().isdigit():
            self.fail("invalid date")
        start = self.pos
        while self.peek().isdigit():
            self.pos += 1
        digits = self.text[start:self.pos]
        if len(digits) > 15:
            self.fail("date out of range")
        value = -int(digits) if negative else int(digits)
        if not INT_MIN <= value <= INT_MAX:
            self.fail("date out of range")
        return {"type": "date", "value": value}

    def parse_display_string(self):
        assert self.peek() == "%"
        self.pos += 1
        if self.peek() != '"':
            self.fail("invalid display string")
        self.pos += 1
        raw = bytearray()
        while True:
            if self.eof():
                self.fail("unterminated display string")
            char = self.peek()
            if char == '"':
                self.pos += 1
                break
            if char == "%":
                hexpair = self.text[self.pos + 1:self.pos + 3]
                if len(hexpair) != 2 or not set(hexpair) <= _LOWER_HEX:
                    self.fail("invalid display string escape")
                raw.append(int(hexpair, 16))
                self.pos += 3
            elif "\x20" <= char <= "\x7e":
                raw.append(ord(char))
                self.pos += 1
            else:
                self.fail("invalid display string character")
        try:
            decoded = bytes(raw).decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise SfvError(f"invalid UTF-8 in display string: {exc}") from exc
        return {"type": "display_string", "value": decoded}

    def parse_key(self):
        start = self.pos
        if self.peek() not in _KEY_START:
            self.fail("invalid key")
        self.pos += 1
        while self.peek() and self.peek() in _KEY_CHARS:
            self.pos += 1
        return self.text[start:self.pos]

    def parse_params(self):
        params = []
        while self.peek() == ";":
            self.pos += 1
            self.skip_sp()
            key = self.parse_key()
            if self.peek() == "=":
                self.pos += 1
                value = self.parse_bare_item()
            else:
                value = {"type": "boolean", "value": True}
            params.append([key, value])
        return _dedupe_pairs(params)

    def parse_item(self):
        value = self.parse_bare_item()
        return {"kind": "item", "value": value, "params": self.parse_params()}

    def parse_member(self):
        if self.peek() == "(":
            return self.parse_inner_list()
        return self.parse_item()

    def parse_inner_list(self):
        assert self.peek() == "("
        self.pos += 1
        self.skip_sp()
        if self.eof():
            self.fail("unterminated inner list")
        items = []
        while not self.eof() and self.peek() != ")":
            items.append(self.parse_item())
            if self.eof():
                self.fail("unterminated inner list")
            if self.peek() == " ":
                self.skip_sp()
            elif self.peek() != ")":
                self.fail("invalid inner list separator")
        if self.eof():
            self.fail("unterminated inner list")
        self.pos += 1  # consume ")"
        return {"kind": "inner_list", "items": items, "params": self.parse_params()}

    def finish_list(self):
        members = []
        while True:
            members.append(self.parse_member())
            trailing = self.skip_ows()
            if self.eof():
                if "\t" in trailing:
                    self.fail("trailing whitespace must be SP")
                return members
            if self.peek() != ",":
                self.fail("expected comma")
            self.pos += 1
            self.skip_ows()
            if self.eof():
                self.fail("trailing comma")

    def finish_dictionary(self):
        members = []
        while True:
            key = self.parse_key()
            if self.peek() == "=":
                self.pos += 1
                value = self.parse_member()
            else:
                value = {"kind": "item", "value": {"type": "boolean", "value": True}, "params": self.parse_params()}
            members.append([key, value])
            trailing = self.skip_ows()
            if self.eof():
                if "\t" in trailing:
                    self.fail("trailing whitespace must be SP")
                return _dedupe_pairs(members)
            if self.peek() != ",":
                self.fail("expected comma")
            self.pos += 1
            self.skip_ows()
            if self.eof():
                self.fail("trailing comma")


def _parse_field_text(field_type, raw):
    if not isinstance(raw, str):
        raise SfvError("raw field must be a string")
    for char in raw:
        if ord(char) > 0x7F or (ord(char) < 0x20 and char != "\t"):
            raise SfvError(f"non-ASCII or control character in field: {char!r}")
    # Top-level prose allows leading SP only (not HTAB).
    start = 0
    while start < len(raw) and raw[start] == " ":
        start += 1
    text = raw[start:]
    parser = _Parser(text)
    if field_type == "item":
        value = parser.parse_item()
        leading = parser.skip_ows()
        if not parser.eof():
            raise SfvError(f"trailing text after item: {parser.peek()!r}")
        if "\t" in leading:
            raise SfvError("trailing whitespace must be SP")
        return value
    if field_type == "list":
        if parser.eof():
            return []
        return parser.finish_list()
    if parser.eof():
        return []
    return parser.finish_dictionary()


def _serialize_bare_item(bare):
    if not isinstance(bare, dict):
        raise SfvError("bare item must be a dict")
    btype = bare.get("type")
    val = bare.get("value")
    if btype == "integer":
        if isinstance(val, bool):
            raise SfvError("boolean is not an integer")
        if isinstance(val, float):
            raise SfvError(f"integer value must be integral: {val!r}")
        try:
            number = int(val)
        except (TypeError, ValueError) as exc:
            raise SfvError(f"invalid integer: {val!r}") from exc
        if isinstance(val, str) and str(number) != val.strip():
            raise SfvError(f"invalid integer: {val!r}")
        if not INT_MIN <= number <= INT_MAX:
            raise SfvError(f"integer out of range: {val!r}")
        return str(number)
    if btype == "decimal":
        return _format_decimal(val)
    if btype == "string":
        if not isinstance(val, str):
            raise SfvError("string value must be a str")
        out = []
        for char in val:
            if not "\x20" <= char <= "\x7e":
                raise SfvError(f"invalid string character: {char!r}")
            if char in ('"', "\\"):
                out.append("\\")
            out.append(char)
        return '"' + "".join(out) + '"'
    if btype == "token":
        _validate_token(val)
        return val
    if btype == "binary":
        _validate_base64(val)
        return f":{val}:"
    if btype == "boolean":
        if not isinstance(val, bool):
            raise SfvError("boolean value must be a bool")
        return "?1" if val else "?0"
    if btype == "date":
        if isinstance(val, bool):
            raise SfvError("boolean is not a date")
        if isinstance(val, float):
            raise SfvError(f"date value must be integral: {val!r}")
        try:
            number = int(val)
        except (TypeError, ValueError) as exc:
            raise SfvError(f"invalid date: {val!r}") from exc
        if isinstance(val, str) and str(number) != val.strip():
            raise SfvError(f"invalid date: {val!r}")
        if not INT_MIN <= number <= INT_MAX:
            raise SfvError(f"date out of range: {val!r}")
        return f"@{number}"
    if btype == "display_string":
        if not isinstance(val, str):
            raise SfvError("display_string value must be a str")
        out = []
        for char in val:
            codepoint = ord(char)
            if 0x20 <= codepoint <= 0x7E and char not in ('"', "%"):
                out.append(char)
            else:
                try:
                    encoded = char.encode("utf-8", "strict")
                except UnicodeEncodeError as exc:
                    raise SfvError(f"invalid display_string character: {exc}") from exc
                out.extend(f"%{byte:02x}" for byte in encoded)
        return '%"' + "".join(out) + '"'
    raise SfvError(f"unsupported bare item type: {btype!r}")


def _serialize_params(params):
    if not params:
        return ""
    if not isinstance(params, list):
        raise SfvError("params must be a list of [key, bare_item] pairs")
    chunks = []
    for key, value in _dedupe_pairs(params):
        _validate_key(key)
        if isinstance(value, dict) and value.get("type") == "boolean" and value.get("value") is True:
            chunks.append(f";{key}")
        else:
            chunks.append(f";{key}={_serialize_bare_item(value)}")
    return "".join(chunks)


def _serialize_member(node):
    if not isinstance(node, dict):
        raise SfvError("member must be a dict")
    kind = node.get("kind")
    if kind == "item":
        if "value" not in node:
            raise SfvError("item member missing value")
        return _serialize_bare_item(node["value"]) + _serialize_params(node.get("params", []))
    if kind == "inner_list":
        items = node.get("items", [])
        if not isinstance(items, list):
            raise SfvError("inner list items must be a list")
        inner = " ".join(_serialize_member(it) for it in items)
        return f"({inner}){_serialize_params(node.get('params', []))}"
    raise SfvError(f"unsupported member kind: {kind!r}")


def _serialize_dict_member(key, node):
    _validate_key(key)
    if not isinstance(node, dict):
        raise SfvError("dictionary member must be a dict")
    if node.get("kind") == "item":
        bare = node.get("value") or {}
        if bare.get("type") == "boolean" and bare.get("value") is True:
            return f"{key}{_serialize_params(node.get('params', []))}"
    return f"{key}={_serialize_member(node)}"


def parse_field(field_type, raw=None, lines=None):
    """Parse a structured HTTP field value string."""
    if field_type not in VALID_FIELD_TYPES:
        raise SfvError(f"unsupported field_type: {field_type!r}")
    if raw is None and lines is not None:
        if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
            raise SfvError("lines must be a list of strings")
        raw = ", ".join(lines)
    return _parse_field_text(field_type, raw)


def serialize_field(field_type, value):
    """Serialize a structured field AST into a header string."""
    if field_type not in VALID_FIELD_TYPES:
        raise SfvError(f"unsupported field_type: {field_type!r}")
    if field_type == "item":
        return _serialize_member(value)
    if not isinstance(value, list):
        raise SfvError(f"{field_type} value must be a list")
    if field_type == "list":
        return ", ".join(_serialize_member(member) for member in value)
    entries = []
    for entry in value:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            raise SfvError("dictionary entries must be [key, member] pairs")
        entries.append(list(entry))
    return ", ".join(_serialize_dict_member(key, node) for key, node in _dedupe_pairs(entries))


def roundtrip_field(field_type, raw=None, lines=None):
    """Parse, serialize, and re-parse a structured field."""
    ast1 = parse_field(field_type, raw=raw, lines=lines)
    canon1 = serialize_field(field_type, ast1)
    ast2 = parse_field(field_type, raw=canon1)
    canon2 = serialize_field(field_type, ast2)
    return {"canonical": canon1, "idempotent": ast1 == ast2 and canon1 == canon2, "value": ast1}


def _case_source(op):
    """Return (raw, lines) for a parse/roundtrip operation, validating exclusivity."""
    raw = op.get("raw")
    lines = op.get("lines")
    if raw is not None and lines is not None:
        raise SfvError("raw and lines are mutually exclusive")
    if raw is None and lines is None:
        raise SfvError("operation requires raw or lines")
    return raw, lines


def evaluate_case(case, default_name="case"):
    """Evaluate a JSON case of structured field operations."""
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict):
            raise SfvError("case must be a JSON object")
        operations = case.get("operations")
        if not isinstance(operations, list):
            raise SfvError("operations must be a list")
        results = []
        for op in operations:
            if not isinstance(op, dict):
                raise SfvError("operation must be an object")
            kind = op.get("op")
            ftype = op.get("field_type")
            if kind == "parse":
                raw, lines = _case_source(op)
                ast = parse_field(ftype, raw=raw, lines=lines)
                canon = serialize_field(ftype, ast)
                results.append({"op": "parse", "field_type": ftype, "value": ast, "canonical": canon})
            elif kind == "serialize":
                if "value" not in op:
                    raise SfvError("serialize operation requires value")
                canon = serialize_field(ftype, op["value"])
                results.append({"op": "serialize", "field_type": ftype, "canonical": canon})
            elif kind == "roundtrip":
                raw, lines = _case_source(op)
                rt = roundtrip_field(ftype, raw=raw, lines=lines)
                results.append({"op": "roundtrip", "field_type": ftype, **rt})
            else:
                raise SfvError(f"unsupported op: {kind!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except SfvError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        return {"name": name, "valid": False, "error": f"malformed case: {exc}", "results": []}
