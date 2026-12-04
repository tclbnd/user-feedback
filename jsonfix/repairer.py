"""Streaming JSON repair engine for broken LLM structured output.

A hand-written, tokenizer-free recursive descent parser that walks the raw
text character by character.  Being lexically aware of string boundaries
means comments, code fences and commas that appear *inside* strings (URLs,
markdown snippets, Windows paths, ...) are never mangled.

Repair decisions are collected as diagnostic tag names (see README.md):

    STRIPPED_FENCE, STRIPPED_PROSE, STRIPPED_COMMENT,
    SINGLE_QUOTED_STRING, UNESCAPED_CONTROL_CHAR, INVALID_ESCAPE,
    AUTO_CLOSED_STRING, UNQUOTED_KEY, NONSTANDARD_LITERAL,
    NON_FINITE_NUMBER, NONSTANDARD_NUMBER, TRAILING_COMMA, MISSING_COMMA,
    AUTO_CLOSED_CONTAINER, AUTO_FILLED_NULL, TRAILING_TEXT, UNREPAIRABLE
"""

import json

__all__ = ["repair_json", "run_scenario"]


class _Unrepairable(Exception):
    """Raised internally when no plausible JSON value can be recovered."""


def _strict_load(text):
    """Strict RFC 8259 parse; NaN / Infinity are rejected as well."""

    def reject(value):
        raise ValueError(value)

    return json.loads(text, parse_constant=reject)


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


# Characters that may legally begin a top-level JSON-ish value after prose.
_VALUE_START = set('{["\'-+0123456789.tTfNn')
_IDENT_START = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_$"
)
_IDENT_PART = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_$-"
)
# First letters of true / false / null / NaN / Infinity / undefined / Python
# literals -- anything that may begin a bareword value.
_WORD_START = set("tTfFNnIu")
_CONTROL_WS = {"\n": "\n", "\r": "\r", "\t": "\t"}
_ESCAPES = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}


def _extract_fence(text):
    """Extract the first Markdown fenced block without touching strings."""
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch in ('"', "'"):
            quote = ch
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if text.startswith("```", i):
            j = i + 3
            while j < n and text[j] not in "\r\n":
                j += 1
            # skip exactly one line terminator (CRLF, LF or CR)
            if j < n and text[j] == "\r":
                j += 1
                if j < n and text[j] == "\n":
                    j += 1
            elif j < n and text[j] == "\n":
                j += 1
            close = text.find("```", j)
            if close == -1:  # truncated fence: run to EOF
                return text[j:], True
            return text[j:close], True
        i += 1
    return text, False


def _extract_prose(text):
    """Locate the first plausible JSON value start after leading prose."""
    stripped = text.strip()
    if stripped and stripped[0] in _VALUE_START:
        return text, False
    for idx, ch in enumerate(text):
        if ch in "{[":
            return text[idx:], True
    raise _Unrepairable()


class _RepairParser:
    """Recursive descent parser with tolerance for truncated / relaxed JSON."""

    def __init__(self, text):
        self.s = text
        self.n = len(text)
        self.i = 0
        self.repairs = set()

    # ------------------------------------------------------------------ utils
    def _tag(self, name):
        self.repairs.add(name)

    def _skip_ws(self):
        """Skip whitespace and comments; comments never cross string bounds."""
        s = self.s
        n = self.n
        i = self.i
        while i < n:
            ch = s[i]
            if ch in " \t\r\n":
                i += 1
                continue
            if ch == "#" or (ch == "/" and i + 1 < n and s[i + 1] == "/"):
                self._tag("STRIPPED_COMMENT")
                i += 2 if ch == "/" else 1
                while i < n and s[i] not in "\r\n":
                    i += 1
                continue
            if ch == "/" and i + 1 < n and s[i + 1] == "*":
                self._tag("STRIPPED_COMMENT")
                i += 2
                end = s.find("*/", i)
                if end == -1:  # unterminated block comment runs to EOF
                    i = n
                else:
                    i = end + 2
                continue
            break
        self.i = i

    def _match(self, ch):
        self._skip_ws()
        if self.i < self.n and self.s[self.i] == ch:
            self.i += 1
            return True
        return False

    def _read_identifier(self):
        s = self.s
        n = self.n
        start = self.i
        if self.i < n and s[self.i] in _IDENT_START:
            self.i += 1
            while self.i < n and s[self.i] in _IDENT_PART:
                self.i += 1
        return s[start:self.i]

    # ---------------------------------------------------------------- strings
    def _parse_string(self):
        s = self.s
        n = self.n
        quote = s[self.i]
        if quote == "'":
            self._tag("SINGLE_QUOTED_STRING")
        self.i += 1
        out = []
        closed = False
        while self.i < n:
            ch = s[self.i]
            if ch == quote:
                self.i += 1
                closed = True
                break
            if ch == "\\":
                self.i += 1
                if self.i >= n:
                    # dangling backslash at EOF: drop it, string auto-closes
                    self._tag("INVALID_ESCAPE")
                    break
                esc = s[self.i]
                if esc == quote:
                    # reversal of the delimiter itself, e.g. \' inside '...'
                    out.append(esc)
                    self.i += 1
                    continue
                if esc in _CONTROL_WS:
                    self._tag("UNESCAPED_CONTROL_CHAR")
                    out.append(_CONTROL_WS[esc])
                    self.i += 1
                    continue
                if esc in _ESCAPES:
                    out.append(_ESCAPES[esc])
                    self.i += 1
                    continue
                if esc == "u":
                    hexd = s[self.i + 1:self.i + 5]
                    if len(hexd) == 4 and all(
                        c in "0123456789abcdefABCDEF" for c in hexd
                    ):
                        out.append(chr(int(hexd, 16)))
                        self.i += 5
                        continue
                    # truncated / malformed unicode escape: keep the literal
                    # 'u' plus whatever hex digits remain, dropping the slash
                    self._tag("INVALID_ESCAPE")
                    out.append("u")
                    self.i += 1
                    consumed = 0
                    while (
                        consumed < 4
                        and self.i < n
                        and s[self.i] in "0123456789abcdefABCDEF"
                    ):
                        out.append(s[self.i])
                        self.i += 1
                        consumed += 1
                    continue
                # any other backslash escape: decode to the literal char
                self._tag("INVALID_ESCAPE")
                out.append(esc)
                self.i += 1
                continue
            if ch in "\n\r\t":
                self._tag("UNESCAPED_CONTROL_CHAR")
                out.append(ch)
                self.i += 1
                continue
            out.append(ch)
            self.i += 1
        if not closed:
            self._tag("AUTO_CLOSED_STRING")
        return "".join(out)

    # ---------------------------------------------------------------- numbers
    def _parse_number(self):
        s = self.s
        n = self.n
        start = self.i
        nonstandard = False

        if s[self.i] == "+":
            nonstandard = True
            self.i += 1
        elif s[self.i] == "-":
            self.i += 1

        integer_digits = 0
        if self.i < n and s[self.i] == ".":
            nonstandard = True  # leading dot, e.g. .5
        while self.i < n and s[self.i].isdigit():
            integer_digits += 1
            self.i += 1
        if self.i < n and s[self.i] == ".":
            self.i += 1
            frac_digits = 0
            while self.i < n and s[self.i].isdigit():
                frac_digits += 1
                self.i += 1
            if frac_digits == 0:
                nonstandard = True  # trailing dot, e.g. 5.
        if self.i < n and s[self.i] in "eE":
            exp_start = self.i
            self.i += 1
            if self.i < n and s[self.i] in "+-":
                self.i += 1
            exp_digits = 0
            while self.i < n and s[self.i].isdigit():
                exp_digits += 1
                self.i += 1
            if exp_digits == 0:
                # truncated exponent such as 1.2e+ -> restore the mantissa but
                # still consume the dangling e[+/-] so it is not reparsed
                nonstandard = True
                end = exp_start
            else:
                end = self.i
        else:
            end = self.i
        token = s[start:end]
        core = token[1:] if token[:1] in "+-" else token
        if integer_digits > 1 and core.startswith("0"):
            nonstandard = True  # leading-zero integer like 007
        if nonstandard:
            self._tag("NONSTANDARD_NUMBER")
        numeric = token[1:] if token[:1] == "+" else token
        if "." in numeric:
            return float(numeric)
        return int(numeric)

    # -------------------------------------------------------------- barewords
    def _parse_word(self):
        s = self.s
        n = self.n
        sign = 1
        if s[self.i] == "-":
            sign = -1
            self.i += 1
            self._skip_ws()
        elif s[self.i] == "+":
            self.i += 1
            self._skip_ws()

        # NaN / Infinity (possibly signed) -> null
        if s.startswith("Infinity", self.i) and not (
            self.i + 8 < n and s[self.i + 8] in _IDENT_PART
        ):
            self.i += 8
            self._tag("NON_FINITE_NUMBER")
            return None
        if s.startswith("NaN", self.i) and not (
            self.i + 3 < n and s[self.i + 3] in _IDENT_PART
        ):
            self.i += 3
            self._tag("NON_FINITE_NUMBER")
            return None

        word = self._read_identifier()
        table = {
            "true": (True, False),
            "false": (False, False),
            "null": (None, False),
            "True": (True, True),
            "False": (False, True),
            "None": (None, True),
            "undefined": (None, True),
        }
        if word in table:
            value, tagged = table[word]
            if tagged:
                self._tag("NONSTANDARD_LITERAL")
            return value
        if word == "":
            raise _Unrepairable()
        # Unknown bare identifier in value position: keep it as a string so
        # the surrounding structure can still be recovered.
        if sign == -1:
            word = "-" + word
        return word

    # ------------------------------------------------------------------ values
    def _parse_value(self):
        self._skip_ws()
        if self.i >= self.n:
            raise _Unrepairable()
        ch = self.s[self.i]
        if ch in '"\'':
            return self._parse_string()
        if ch == "{":
            return self._parse_object()
        if ch == "[":
            return self._parse_array()
        if ch.isdigit() or ch in "-+.":
            # signed non-finite numbers start with +/- followed by a letter
            if ch in "-+" and (
                self.i + 1 >= self.n
                or (
                    not self.s[self.i + 1].isdigit()
                    and self.s[self.i + 1] != "."
                )
            ):
                return self._parse_word()
            return self._parse_number()
        if ch in _WORD_START:
            return self._parse_word()
        raise _Unrepairable()

    # ----------------------------------------------------------------- object
    def _parse_object(self):
        s = self.s
        self.i += 1  # consume '{'
        obj = {}
        self._skip_ws()
        if self._match("}"):
            return obj

        while True:
            self._skip_ws()
            if self.i >= self.n:
                self._tag("AUTO_CLOSED_CONTAINER")
                break
            if s[self.i] == "}":
                self.i += 1
                break
            if s[self.i] == ",":
                # tolerate a stray leading / repeated comma
                self.i += 1
                self._tag("TRAILING_COMMA")
                continue

            # ---- key
            if s[self.i] in '"\'':
                key = self._parse_string()
            elif s[self.i] in _IDENT_START:
                self._tag("UNQUOTED_KEY")
                key = self._read_identifier()
            else:
                raise _Unrepairable()

            # ---- colon
            self._skip_ws()
            if self.i < self.n and s[self.i] == ":":
                self.i += 1
            # a missing colon is a structural error; the value follows anyway

            # ---- value
            self._skip_ws()
            if self.i >= self.n:
                self._tag("AUTO_FILLED_NULL")
                self._tag("AUTO_CLOSED_CONTAINER")
                obj[key] = None
                break
            if s[self.i] in ",}":
                self._tag("AUTO_FILLED_NULL")
                obj[key] = None
                if s[self.i] == "}":
                    self.i += 1
                    break
                # comma directly after the key: consume and continue
                self.i += 1
                self._skip_ws()
                if self.i >= self.n:
                    self._tag("TRAILING_COMMA")
                    self._tag("AUTO_CLOSED_CONTAINER")
                    break
                if s[self.i] == "}":
                    self.i += 1
                    self._tag("TRAILING_COMMA")
                    break
                continue
            obj[key] = self._parse_value()

            # ---- separator
            self._skip_ws()
            if self.i >= self.n:
                self._tag("AUTO_CLOSED_CONTAINER")
                break
            if s[self.i] == ",":
                self.i += 1
                self._skip_ws()
                if self.i >= self.n:
                    self._tag("TRAILING_COMMA")
                    self._tag("AUTO_CLOSED_CONTAINER")
                    break
                if s[self.i] == "}":
                    self.i += 1
                    self._tag("TRAILING_COMMA")
                    break
                continue
            if s[self.i] == "}":
                self.i += 1
                break
            # no comma before the next member
            self._tag("MISSING_COMMA")
        return obj

    # ------------------------------------------------------------------ array
    def _parse_array(self):
        s = self.s
        self.i += 1  # consume '['
        arr = []
        self._skip_ws()
        if self._match("]"):
            return arr

        while True:
            self._skip_ws()
            if self.i >= self.n:
                self._tag("AUTO_CLOSED_CONTAINER")
                break
            if s[self.i] == "]":
                self.i += 1
                break
            if s[self.i] == ",":
                self.i += 1
                self._tag("TRAILING_COMMA")
                continue

            arr.append(self._parse_value())

            self._skip_ws()
            if self.i >= self.n:
                self._tag("AUTO_CLOSED_CONTAINER")
                break
            if s[self.i] == ",":
                self.i += 1
                self._skip_ws()
                if self.i >= self.n:
                    self._tag("TRAILING_COMMA")
                    self._tag("AUTO_CLOSED_CONTAINER")
                    break
                if s[self.i] == "]":
                    self.i += 1
                    self._tag("TRAILING_COMMA")
                    break
                continue
            if s[self.i] == "]":
                self.i += 1
                break
            self._tag("MISSING_COMMA")
        return arr

    # -------------------------------------------------------------------- run
    def parse(self):
        value = self._parse_value()
        self._skip_ws()
        if self.i < self.n:
            self._tag("TRAILING_TEXT")
        return value


def _failure(repairs):
    tags = set(repairs)
    tags.add("UNREPAIRABLE")
    return {
        "op": "repair",
        "ok": False,
        "error_code": "UNREPAIRABLE",
        "value": None,
        "canonical_json": None,
        "repairs": sorted(tags),
    }


def repair_json(raw):
    """Repair one broken JSON payload and return the contract report."""
    text = raw.strip()

    # 1) Strict fast path: already-valid RFC 8259 input needs no repairs.
    if text:
        try:
            value = _strict_load(text)
            return {
                "op": "repair",
                "ok": True,
                "error_code": None,
                "value": value,
                "canonical_json": _canonical(value),
                "repairs": [],
            }
        except Exception:
            pass

    if not text:
        return _failure(set())

    repairs = set()

    # 2) Fenced markdown block extraction (string aware).
    try:
        text, fenced = _extract_fence(text)
        if fenced:
            repairs.add("STRIPPED_FENCE")
            text = text.strip()

        # 3) Leading prose extraction.
        text, prose = _extract_prose(text)
        if prose:
            repairs.add("STRIPPED_PROSE")
    except _Unrepairable:
        return _failure(repairs)

    # 4) Lexical recursive-descent repair.
    parser = _RepairParser(text)
    try:
        value = parser.parse()
    except _Unrepairable:
        return _failure(repairs | parser.repairs)
    except Exception:
        return _failure(repairs | parser.repairs)

    repairs |= parser.repairs
    return {
        "op": "repair",
        "ok": True,
        "error_code": None,
        "value": value,
        "canonical_json": _canonical(value),
        "repairs": sorted(repairs),
    }


def run_scenario(operations):
    return [repair_json(item["raw"]) for item in operations]
