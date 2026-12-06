"""Validate, normalize and summarize JSON5 1.0.0 configuration documents.

The parser is a small recursive-descent implementation using only the Python
standard library.  It keeps source positions (Unicode code points, 1-based)
and reports machine-readable syntax errors through ``Json5Error``.
"""

import argparse
import json
import math
import sys
import unicodedata
from pathlib import Path


# Deeply nested configuration documents should not be rejected merely because
# Python's default recursive limit is conservative.  The parser is still
# recursive, but the limit is raised for the CLI/imported module.
try:
    sys.setrecursionlimit(max(10000, sys.getrecursionlimit()))
except (ValueError, RecursionError):
    pass


class Json5Error(Exception):
    """A JSON5 lexical or structural error with a source location."""

    def __init__(self, code, line=1, column=1):
        super().__init__("%s at line %s, column %s" % (code, line, column))
        self.code = code
        self.line = line
        self.column = column


def error(code, line=1, column=1):
    """Build the machine-readable error envelope emitted by the CLI."""
    return {"error": {"code": code, "line": line, "column": column}}


def _is_line_terminator(ch):
    return ch in ("\n", "\r", " ", " ")


def _is_whitespace(ch):
    # str.isspace covers the Unicode White_Space set; U+FEFF is additionally
    # accepted as a BOM/zero-width no-break space by JSON5/ECMAScript.
    return bool(ch) and (ch.isspace() or ch == "﻿")


def _is_identifier_start(ch):
    if not ch:
        return False
    if ch in ("$", "_"):
        return True
    return unicodedata.category(ch) in ("Lu", "Ll", "Lt", "Lm", "Lo", "Nl")


def _is_identifier_part(ch):
    if not ch:
        return False
    return (
        _is_identifier_start(ch)
        or unicodedata.category(ch) in ("Mn", "Mc", "Nd", "Pc")
        or ch in ("‌", "‍")
    )


def _hex_value(ch):
    if "0" <= ch <= "9":
        return ord(ch) - ord("0")
    if "a" <= ch <= "f":
        return ord(ch) - ord("a") + 10
    if "A" <= ch <= "F":
        return ord(ch) - ord("A") + 10
    return -1


def combine_surrogate_pairs(text):
    """Combine escaped UTF-16 surrogate pairs into one Unicode code point."""
    result = []
    index = 0
    while index < len(text):
        code = ord(text[index])
        if 0xD800 <= code <= 0xDBFF and index + 1 < len(text):
            low = ord(text[index + 1])
            if 0xDC00 <= low <= 0xDFFF:
                value = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
                result.append(chr(value))
                index += 2
                continue
        result.append(text[index])
        index += 1
    return "".join(result)


def stats(root):
    """Count every object member and every source/value tree node."""
    keys = 0
    values = 0
    pending = [root]
    while pending:
        node = pending.pop()
        values += 1
        if isinstance(node, dict):
            keys += len(node)
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    return {"keys": keys, "values": values}


def normalize_nonfinite(node):
    """Convert JSON5 non-finite numbers to the required JSON-safe markers."""
    if isinstance(node, dict):
        return {key: normalize_nonfinite(value) for key, value in node.items()}
    if isinstance(node, list):
        return [normalize_nonfinite(value) for value in node]
    if isinstance(node, float) and not math.isfinite(node):
        if math.isnan(node):
            marker = "NaN"
        elif node > 0:
            marker = "Infinity"
        else:
            marker = "-Infinity"
        return {"$number": marker}
    return node


class Json5Parser:
    """Recursive-descent parser for the JSON5 1.0.0 grammar."""

    def __init__(self, source):
        self.source = source
        self.size = len(source)
        self.index = 0
        self.line = 1
        self.column = 1
        self.warnings = []

    # -- source position and primitive scanning ---------------------------

    def position(self):
        return self.line, self.column

    def peek(self, offset=0):
        index = self.index + offset
        if 0 <= index < self.size:
            return self.source[index]
        return ""

    def advance(self):
        """Consume one Unicode code point and update line/column."""
        ch = self.source[self.index]
        self.index += 1

        if ch == "\r":
            self.line += 1
            self.column = 1
            # CRLF is one line break and therefore one newline location.
            if self.index < self.size and self.source[self.index] == "\n":
                self.index += 1
        elif _is_line_terminator(ch):
            self.line += 1
            self.column = 1
        else:
            self.column += 1
        return ch

    def skip_trivia(self):
        """Skip JSON5 whitespace and both comment forms."""
        while True:
            while self.index < self.size and _is_whitespace(self.peek()):
                self.advance()

            if self.source.startswith("//", self.index):
                self.advance()
                self.advance()
                while self.index < self.size and not _is_line_terminator(self.peek()):
                    self.advance()
                continue

            if self.source.startswith("/*", self.index):
                start_line, start_column = self.position()
                self.advance()
                self.advance()
                closed = False
                while self.index < self.size:
                    if self.source.startswith("*/", self.index):
                        self.advance()
                        self.advance()
                        closed = True
                        break
                    self.advance()
                if not closed:
                    raise Json5Error("UNCLOSED_COMMENT", start_line, start_column)
                continue

            break

    def read_hex(self, count, code, line, column):
        digits = []
        for _ in range(count):
            ch = self.peek()
            value = _hex_value(ch)
            if value < 0:
                raise Json5Error(code, line, column)
            digits.append(ch)
            self.advance()
        return int("".join(digits), 16)

    # -- entry point and values --------------------------------------------

    def parse_document(self):
        self.skip_trivia()
        value = self.parse_value()
        self.skip_trivia()
        if self.index != self.size:
            raise Json5Error("TRAILING_DATA", *self.position())
        return value

    def parse_value(self):
        ch = self.peek()
        if ch == "":
            raise Json5Error("EXPECTED_VALUE", *self.position())
        if ch == "{":
            return self.parse_object()
        if ch == "[":
            return self.parse_array()
        if ch in ("\"", "'"):
            return self.parse_string()
        if ch == "t":
            return self.parse_keyword("true", True)
        if ch == "f":
            return self.parse_keyword("false", False)
        if ch == "n":
            if self.source.startswith("null", self.index):
                return self.parse_keyword("null", None)
            raise Json5Error("EXPECTED_VALUE", *self.position())
        if ch in ("+", "-", ".", "I", "N") or ch.isdigit():
            return self.parse_number()
        raise Json5Error("EXPECTED_VALUE", *self.position())

    def parse_keyword(self, literal, value):
        line, column = self.position()
        if not self.source.startswith(literal, self.index):
            raise Json5Error("EXPECTED_VALUE", line, column)
        for _ in literal:
            self.advance()
        return value

    # -- objects and arrays -------------------------------------------------

    def parse_object(self):
        self.advance()  # '{'
        obj = {}
        self.skip_trivia()

        if self.peek() == "}":
            self.advance()
            return obj

        while True:
            key, key_position = self.parse_key()
            self.skip_trivia()

            if self.peek() != ":":
                raise Json5Error("EXPECTED_COLON", *self.position())
            self.advance()  # ':'

            self.skip_trivia()
            value = self.parse_value()

            # Keys are decoded before this comparison, so different quote
            # styles, escapes and Unicode spellings that decode alike collide.
            if key in obj:
                raise Json5Error("DUPLICATE_KEY", key_position[0], key_position[1])
            obj[key] = value

            self.skip_trivia()
            ch = self.peek()
            if ch == ",":
                self.advance()
                self.skip_trivia()
                if self.peek() == "}":
                    self.advance()
                    # A comma directly before the closing brace is a raw
                    # trailing separator accepted by JSON5.
                    self.warnings.append("RAW_SEPARATOR")
                    return obj
                if self.index >= self.size:
                    raise Json5Error("EXPECTED_DELIMITER", *self.position())
                continue

            if ch == "}":
                self.advance()
                return obj

            raise Json5Error("EXPECTED_DELIMITER", *self.position())

    def parse_array(self):
        self.advance()  # '['
        arr = []
        self.skip_trivia()

        if self.peek() == "]":
            self.advance()
            return arr

        while True:
            arr.append(self.parse_value())
            self.skip_trivia()

            ch = self.peek()
            if ch == ",":
                self.advance()
                self.skip_trivia()
                if self.peek() == "]":
                    self.advance()
                    self.warnings.append("RAW_SEPARATOR")
                    return arr
                if self.index >= self.size:
                    raise Json5Error("EXPECTED_DELIMITER", *self.position())
                continue

            if ch == "]":
                self.advance()
                return arr

            raise Json5Error("EXPECTED_DELIMITER", *self.position())

    def parse_key(self):
        position = self.position()
        ch = self.peek()
        if ch in ("\"", "'"):
            return self.parse_string(), position
        if _is_identifier_start(ch) or (
            ch == "\\" and self.source.startswith("\\u", self.index)
        ):
            return self.parse_identifier(), position
        raise Json5Error("BAD_KEY", position[0], position[1])

    def parse_identifier(self):
        parts = []
        start = self.position()
        while self.index < self.size:
            ch = self.peek()
            if ch == "\\":
                escape_position = self.position()
                self.advance()  # backslash
                if self.peek() != "u":
                    raise Json5Error("BAD_KEY", *escape_position)
                self.advance()  # 'u'
                code = self.read_hex(4, "BAD_KEY", escape_position[0],
                                      escape_position[1])
                parts.append(chr(code))
            elif _is_identifier_part(ch):
                parts.append(ch)
                self.advance()
            else:
                break
        if not parts:
            raise Json5Error("BAD_KEY", start[0], start[1])
        return combine_surrogate_pairs("".join(parts))

    # -- strings ------------------------------------------------------------

    def parse_string(self):
        start_line, start_column = self.position()
        quote = self.advance()
        parts = []

        while True:
            if self.index >= self.size:
                raise Json5Error("UNCLOSED_STRING", start_line, start_column)

            ch = self.peek()
            if ch == quote:
                self.advance()
                return combine_surrogate_pairs("".join(parts))

            if ch == "\\":
                parts.append(self.parse_escape())
                continue

            # JSON5 string continuation is a backslash followed by a line
            # break; a raw line break or control character closes the string
            # lexically and is reported as an unterminated string.
            if _is_line_terminator(ch) or ord(ch) < 0x20:
                raise Json5Error("UNCLOSED_STRING", start_line, start_column)

            parts.append(ch)
            self.advance()

    def parse_escape(self):
        line, column = self.position()
        self.advance()  # backslash

        if self.index >= self.size:
            raise Json5Error("BAD_ESCAPE", line, column)

        escape = self.advance()

        # Backslash + line terminator is a line continuation and contributes
        # no character to the decoded string.
        if _is_line_terminator(escape):
            return ""

        simple_escapes = {
            "\"": "\"",
            "'": "'",
            "\\": "\\",
            "/": "/",
            "b": "\b",
            "f": "\f",
            "n": "\n",
            "r": "\r",
            "t": "\t",
            "v": "\v",
        }
        if escape in simple_escapes:
            return simple_escapes[escape]

        if escape == "x":
            return chr(self.read_hex(2, "BAD_ESCAPE", line, column))
        if escape == "u":
            return chr(self.read_hex(4, "BAD_ESCAPE", line, column))

        raise Json5Error("BAD_ESCAPE", line, column)

    # -- numbers ------------------------------------------------------------

    def parse_number(self):
        start_line, start_column = self.position()
        start_index = self.index
        sign = 1

        ch = self.peek()
        if ch in ("+", "-"):
            if ch == "-":
                sign = -1
            self.advance()
            ch = self.peek()

        if ch in ("I", "N"):
            if self.source.startswith("Infinity", self.index):
                for _ in range(len("Infinity")):
                    self.advance()
                return math.inf if sign >= 0 else -math.inf
            if self.source.startswith("NaN", self.index):
                for _ in range(len("NaN")):
                    self.advance()
                return math.nan
            raise Json5Error("BAD_NUMBER", start_line, start_column)

        # Hexadecimal integers: 0x1f, -0X1F, etc.
        if ch == "0" and self.peek(1) in ("x", "X"):
            self.advance()  # 0
            self.advance()  # x/X
            digits_start = self.index
            while _hex_value(self.peek()) >= 0:
                self.advance()
            if self.index == digits_start:
                raise Json5Error("BAD_NUMBER", *self.position())
            return sign * int(self.source[digits_start:self.index], 16)

        integer_start = self.index
        integer_digits = 0
        while _hex_value(self.peek()) >= 0 and "0" <= self.peek() <= "9":
            self.advance()
            integer_digits += 1

        if integer_digits > 1 and self.source[integer_start] == "0":
            # Point at the first forbidden leading-zero digit.  A number has
            # no line break inside it, so the saved column offset is exact.
            bad_column = start_column + (integer_start + 1 - start_index)
            raise Json5Error("BAD_NUMBER", start_line, bad_column)

        fraction_digits = 0
        has_fraction = False
        dot_position = None
        if self.peek() == ".":
            dot_position = self.position()
            self.advance()
            has_fraction = True
            while "0" <= self.peek() <= "9":
                self.advance()
                fraction_digits += 1

        has_exponent = False
        if self.peek() in ("e", "E"):
            exponent_position = self.position()
            self.advance()
            has_exponent = True
            if self.peek() in ("+", "-"):
                self.advance()
            exponent_digits = 0
            while "0" <= self.peek() <= "9":
                self.advance()
                exponent_digits += 1
            if exponent_digits == 0:
                raise Json5Error("BAD_NUMBER", *exponent_position)

        if integer_digits == 0 and fraction_digits == 0:
            position = dot_position if dot_position is not None else (start_line,
                                                                      start_column)
            raise Json5Error("BAD_NUMBER", position[0], position[1])

        token = self.source[start_index:self.index]
        if has_fraction or has_exponent:
            try:
                return float(token)
            except ValueError:
                raise Json5Error("BAD_NUMBER", start_line, start_column)
        return int(token)


def inspect_text(source):
    """Parse JSON5 text and return the CLI result envelope."""
    parser = Json5Parser(source)
    try:
        value = parser.parse_document()
    except Json5Error as exc:
        return error(exc.code, exc.line, exc.column)
    except RecursionError:
        return error("EXPECTED_VALUE")

    # Statistics are computed before replacing non-finite floats with marker
    # objects; each parsed scalar/container remains one source value node.
    summary = stats(value)
    normalized = normalize_nonfinite(value)
    return {
        "value": normalized,
        "stats": summary,
        "warnings": list(parser.warnings),
    }


def inspect_file(path):
    """Read and validate a UTF-8 JSON5 file."""
    try:
        source = Path(path).read_bytes().decode("utf-8")
    except (OSError, UnicodeError):
        return error("BAD_FIXTURE")
    return inspect_text(source)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Preview a JSON5 configuration document.")
    parser.add_argument("fixture", type=Path, help="UTF-8 JSON5 file to validate")
    parser.add_argument("--json", action="store_true",
                        help="accepted for CLI compatibility; output is always JSON")
    args = parser.parse_args(argv)

    result = inspect_file(args.fixture)
    try:
        output = json.dumps(result, ensure_ascii=True, allow_nan=False)
    except (ValueError, RecursionError):
        # The parser normally produces only JSON-safe values; keep the CLI
        # contract even if an unexpected serialization problem occurs.
        result = error("EXPECTED_VALUE")
        output = json.dumps(result, ensure_ascii=True)

    sys.stdout.write(output + "\n")
    return 1 if "error" in result else 0


if __name__ == "__main__":
    raise SystemExit(main())
