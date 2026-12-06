"""W3C RDF 1.1 Turtle parser producing deterministic N-Triples.

Implements the Turtle grammar (https://www.w3.org/TR/turtle/) together with
SPARQL style ``BASE``/``PREFIX`` directives, RFC 3986 relative reference
resolution and N-Triples 1.1 serialisation using only the Python standard
library.
"""
import bisect
import re

RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
RDF_FIRST = "http://www.w3.org/1999/02/22-rdf-syntax-ns#first"
RDF_REST = "http://www.w3.org/1999/02/22-rdf-syntax-ns#rest"
RDF_NIL = "http://www.w3.org/1999/02/22-rdf-syntax-ns#nil"
XSD = "http://www.w3.org/2001/XMLSchema#"

# ---------------------------------------------------------------------------
# Character classes (Turtle grammar, appendix PN)
# ---------------------------------------------------------------------------

_PN_BASE_RANGES = [
    (0x0041, 0x005A), (0x0061, 0x007A),
    (0x00C0, 0x00D6), (0x00D8, 0x00F6), (0x00F8, 0x02FF),
    (0x0370, 0x037D), (0x037F, 0x1FFF),
    (0x200C, 0x200D), (0x2070, 0x218F), (0x2C00, 0x2FEF),
    (0x3001, 0xD7FF), (0xF900, 0xFDCF), (0xFDF0, 0xFFFD),
    (0x10000, 0xEFFFF),
]
_PN_CHARS_RANGES = _PN_BASE_RANGES + [
    (0x0030, 0x0039), (0x00B7, 0x00B7), (0x0300, 0x036F),
    (0x203F, 0x2040),
]
_PN_LOCAL_ESC = set(r"_-.!$&'()*+,;=/?#@%")


def _in_ranges(code, ranges):
    for lo, hi in ranges:
        if lo <= code <= hi:
            return True
    return False


def is_pn_chars_base(ch):
    return _in_ranges(ord(ch), _PN_BASE_RANGES)


def is_pn_chars(ch):
    return _in_ranges(ord(ch), _PN_CHARS_RANGES)


# ---------------------------------------------------------------------------
# RFC 3986 component parsing and relative reference resolution
# ---------------------------------------------------------------------------

# RFC 3986 Appendix B, applied to any URI reference.
_URI_RE = re.compile(
    r"^((?P<scheme>[^:/?#]+):)?(//(?P<authority>[^/?#]*))?"
    r"(?P<path>[^?#]*)(\?(?P<query>[^#]*))?(#(?P<fragment>.*))?$"
)
_FORBIDDEN_IRI_CHARS = set(' <>{}"|\\^`')


def _split_iri(ref):
    match = _URI_RE.match(ref)
    if match is None:  # pragma: no cover - the pattern matches every string
        raise ValueError("bad iri")
    return (
        match.group("scheme"),
        match.group("authority"),
        match.group("path"),
        match.group("query"),
        match.group("fragment"),
    )


def _remove_dot_segments(path):
    output = []
    i = 0
    n = len(path)
    while i < n:
        if path.startswith("../", i):
            i += 3
        elif path.startswith("./", i):
            i += 2
        elif path.startswith("/./", i):
            i += 2
        elif path[i:i + 3] == "/.":
            i += 2
            output.append("/")
        elif path.startswith("/../", i):
            i += 3
            if output:
                output.pop()
        elif path[i:i + 4] == "/..":
            i += 3
            if output:
                output.pop()
            output.append("/")
        elif path[i:i + 2] in ("./", ".", ".."):
            i = n
        else:
            slash = path.find("/", i + 1)
            if slash == -1:
                output.append(path[i:])
                i = n
            else:
                output.append(path[i:slash])
                i = slash
    return "".join(output)


def _merge_path(base_authority, base_path, ref_path):
    if base_authority is not None and base_path == "":
        return "/" + ref_path
    slash = base_path.rfind("/")
    if slash >= 0:
        return base_path[:slash + 1] + ref_path
    return ref_path


def _compose(scheme, authority, path, query, fragment):
    result = ""
    if scheme is not None:
        result += scheme + ":"
    if authority is not None:
        result += "//" + authority
    result += path
    if query is not None:
        result += "?" + query
    if fragment is not None:
        result += "#" + fragment
    return result


def resolve_iri(base, reference):
    """RFC 3986 section 5.2.2 transform references against ``base``."""
    scheme, authority, path, query, fragment = _split_iri(reference)
    if scheme is not None:
        return _compose(scheme, authority, _remove_dot_segments(path),
                        query, fragment)

    b_scheme, b_authority, b_path, b_query, b_frag = _split_iri(base)
    if authority is not None:
        return _compose(b_scheme, authority, _remove_dot_segments(path),
                        query, fragment)

    if path == "" and authority is None and query is None \
            and fragment is None:
        # Strictly empty reference: inherit every base component.
        return _compose(b_scheme, b_authority, b_path, b_query, b_frag)

    if path == "":
        target_path = b_path
        target_query = b_query if query is None else query
    else:
        if path.startswith("/"):
            target_path = _remove_dot_segments(path)
        else:
            target_path = _remove_dot_segments(
                _merge_path(b_authority, b_path, path))
        target_query = query
    return _compose(b_scheme, b_authority, target_path, target_query,
                    fragment)


def _is_hex(ch):
    return ch in "0123456789abcdefABCDEF"


def valid_absolute_iri(iri):
    """Validate a generic absolute URI / IRI (RFC 3986 plus IRI characters)."""
    scheme, authority, path, query, fragment = _split_iri(iri)
    if not scheme or not scheme[0].isalpha() or not all(
            ch.isalnum() or ch in "+-." for ch in scheme):
        return False

    components = []
    if authority is not None:
        components.append(authority)
    components.append(path)
    if query is not None:
        components.append(query)
    if fragment is not None:
        components.append(fragment)

    for component in components:
        if any(ch in _FORBIDDEN_IRI_CHARS for ch in component):
            return False
        i = 0
        while i < len(component):
            ch = component[i]
            if ch == "%":
                if (i + 2 >= len(component)
                        or not _is_hex(component[i + 1])
                        or not _is_hex(component[i + 2])):
                    return False
                i += 3
                continue
            if (ch == "[" and "]" not in component) or (
                    ch == "]" and "[" not in component):
                return False
            i += 1

    if authority is not None:
        host = authority.split("@", 1)[-1]
        if host.startswith("["):
            if not host.endswith("]"):
                return False
        else:
            host = host.split(":")[0]
        if host == "":
            return False
    return True


def iri_error_offset(iri):
    """Return the 0-based offset of the first invalid character, or None."""
    scheme, authority, path, query, fragment = _split_iri(iri)
    if not scheme or not scheme[0].isalpha() or not all(
            ch.isalnum() or ch in "+-." for ch in scheme):
        return 0

    pos = len(scheme) + 1
    if authority is not None:
        start = iri.find("//", pos) + 2
        for offset, ch in enumerate(authority):
            if ch in _FORBIDDEN_IRI_CHARS:
                return start + offset
            if ch == "%":
                if (offset + 2 >= len(authority)
                        or not _is_hex(authority[offset + 1])
                        or not _is_hex(authority[offset + 2])):
                    return start + offset
            if (ch == "[" and "]" not in authority) or (
                    ch == "]" and "[" not in authority):
                return start + offset
        host = authority.split("@", 1)[-1]
        if (host.startswith("[") and not host.endswith("]")) or (
                not host.startswith("[") and host.split(":")[0] == ""):
            return start
        pos = start + len(authority)

    for component in (([path] if path else [])
                      + ([query] if query is not None else [])
                      + ([fragment] if fragment is not None else [])):
        start = iri.find(component, pos)
        for offset, ch in enumerate(component):
            if ch in _FORBIDDEN_IRI_CHARS:
                return start + offset
            if ch == "%":
                if (offset + 2 >= len(component)
                        or not _is_hex(component[offset + 1])
                        or not _is_hex(component[offset + 2])):
                    return start + offset
        pos = start + len(component)
    return None


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------

class TurtleError(Exception):
    def __init__(self, code, line, column):
        super().__init__(code)
        self.code = code
        self.line = line
        self.column = column


class Token:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind
        self.value = value
        self.pos = pos


class Lexer:
    def __init__(self, text):
        self.text = text
        self.n = len(text)
        self.pos = 0
        self.line_starts = [0]
        for index, ch in enumerate(text):
            if ch == "\n":
                self.line_starts.append(index + 1)
            elif ch == "\r":
                if index + 1 < self.n and text[index + 1] == "\n":
                    continue
                self.line_starts.append(index + 1)

    def location(self, pos):
        index = bisect.bisect_right(self.line_starts, pos) - 1
        return index + 1, pos - self.line_starts[index] + 1

    def error(self, code, pos):
        line, column = self.location(pos)
        raise TurtleError(code, line, column)

    def tokens(self):
        text = self.text
        n = self.n
        while self.pos < n:
            ch = text[self.pos]
            if ch in " \t\r\n":
                self.pos += 1
                continue
            if ch == "#":
                while self.pos < n and text[self.pos] not in "\r\n":
                    self.pos += 1
                continue
            start = self.pos
            kind, value = self._next_token()
            yield Token(kind, value, start)

    def _next_token(self):
        text = self.text
        n = self.n
        pos = self.pos
        ch = text[pos]

        if ch == "<":
            return self._scan_iri()
        if ch in "()[];,":
            self.pos = pos + 1
            return ch, ch
        if ch == ".":
            if pos + 1 < n and text[pos + 1].isdigit():
                return self._scan_number()
            self.pos = pos + 1
            return ".", "."
        if ch in "+-":
            if pos + 1 < n and (text[pos + 1].isdigit()
                                or text[pos + 1] == "."):
                if text[pos + 1] == "." and not (
                        pos + 2 < n and text[pos + 2].isdigit()):
                    self.error("SYNTAX_ERROR", pos)
                return self._scan_number()
            self.error("SYNTAX_ERROR", pos)
        if ch.isdigit():
            return self._scan_number()
        if ch in ('"', "'"):
            return self._scan_string()
        if ch == "@":
            self.pos = pos + 1
            if self.pos >= n or not is_pn_chars_base(text[self.pos]):
                self.error("SYNTAX_ERROR", pos)
            start = self.pos
            while self.pos < n and (
                    is_pn_chars(text[self.pos]) or text[self.pos] == "-"):
                self.pos += 1
            keyword = text[start:self.pos]
            if keyword in ("prefix", "base"):
                return "@" + keyword, keyword
            return "LANG", keyword.lower()
        if ch == "^":
            if pos + 1 < n and text[pos + 1] == "^":
                self.pos = pos + 2
                return "DTYPE", "^^"
            self.error("SYNTAX_ERROR", pos)
        if ch == ":":
            return self._scan_pname("", pos)
        if ch == "_":
            if pos + 1 < n and text[pos + 1] == ":":
                return self._scan_blank()
            self.error("SYNTAX_ERROR", pos)
        if is_pn_chars_base(ch):
            return self._scan_word()
        self.error("SYNTAX_ERROR", pos)

    def _scan_word(self):
        text = self.text
        n = self.n
        start = self.pos
        while self.pos < n and is_pn_chars(text[self.pos]):
            self.pos += 1
        if self.pos < n and text[self.pos] == ":":
            prefix = text[start:self.pos]
            return self._scan_pname(prefix, start)
        word = text[start:self.pos]
        upper = word.upper()
        if upper in ("TRUE", "FALSE"):
            return "BOOL", upper == "TRUE"
        if word == "a":
            return "A", "a"
        if upper in ("BASE", "PREFIX"):
            return upper, upper
        self.error("SYNTAX_ERROR", start)

    def _scan_pname(self, prefix, start):
        text = self.text
        n = self.n
        assert text[self.pos] == ":"
        self.pos += 1  # consume ':'
        local_parts = []
        while self.pos < n:
            ch = text[self.pos]
            if is_pn_chars(ch) or ch == ":":
                local_parts.append(ch)
                self.pos += 1
            elif ch == ".":
                local_parts.append(ch)
                self.pos += 1
            elif ch == "%":
                if (self.pos + 2 < n and _is_hex(text[self.pos + 1])
                        and _is_hex(text[self.pos + 2])):
                    local_parts.append(text[self.pos:self.pos + 3])
                    self.pos += 3
                else:
                    self.error("INVALID_IRI", self.pos)
            elif ch == "\\":
                if self.pos + 1 < n and text[self.pos + 1] in _PN_LOCAL_ESC:
                    local_parts.append(text[self.pos + 1])
                    self.pos += 2
                else:
                    self.error("INVALID_ESCAPE", self.pos)
            else:
                break
        # PN_LOCAL may not end with '.': those dots are statement punctuation.
        trailing_dots = 0
        while local_parts and local_parts[-1] == ".":
            local_parts.pop()
            trailing_dots += 1
        if trailing_dots:
            self.pos -= trailing_dots
        local = "".join(local_parts)
        if local and not (is_pn_chars(local[0]) or local[0].isdigit()):
            self.error("SYNTAX_ERROR", self.pos)
        return "PNAME", (prefix, local)

    def _scan_blank(self):
        text = self.text
        n = self.n
        start = self.pos
        self.pos += 2  # consume '_:'
        label_start = self.pos
        if self.pos >= n or not (is_pn_chars_base(text[self.pos])
                                 or text[self.pos].isdigit()):
            self.error("SYNTAX_ERROR", start)
        self.pos += 1
        while self.pos < n and (is_pn_chars(text[self.pos])
                                or text[self.pos] == "."):
            self.pos += 1
        while self.pos > label_start and text[self.pos - 1] == ".":
            self.pos -= 1
        return "BLANK", text[label_start:self.pos]

    def _scan_iri(self):
        text = self.text
        n = self.n
        start = self.pos
        self.pos += 1  # consume '<'
        chars = []
        while self.pos < n:
            ch = text[self.pos]
            if ch == ">":
                self.pos += 1
                return "IRI", "".join(chars)
            if ch in " \t\r\n":
                # Whitespace terminates an IRIREF that was never closed.
                self.error("SYNTAX_ERROR", start)
            if ch in '\x00"{' or ord(ch) < 0x20:
                self.error("INVALID_IRI", self.pos)
            if ch == "\\":
                chars.append(self._scan_uchar())
                continue
            chars.append(ch)
            self.pos += 1
        self.error("SYNTAX_ERROR", start)

    def _scan_uchar(self):
        text = self.text
        start = self.pos
        marker = text[self.pos + 1] if self.pos + 1 < self.n else ""
        if marker == "u":
            width = 4
        elif marker == "U":
            width = 8
        else:
            self.error("INVALID_ESCAPE", self.pos)
        hex_start = self.pos + 2
        hex_end = hex_start + width
        if hex_end > self.n or not all(
                _is_hex(c) for c in text[hex_start:hex_end]):
            self.error("INVALID_ESCAPE", start)
        code = int(text[hex_start:hex_end], 16)
        if 0xD800 <= code <= 0xDFFF or code > 0x10FFFF:
            self.error("INVALID_ESCAPE", start)
        self.pos = hex_end
        return chr(code)

    def _scan_string(self):
        text = self.text
        n = self.n
        start = self.pos
        if text.startswith('"""', self.pos) or text.startswith("'''", self.pos):
            quote = text[self.pos:self.pos + 3]
            self.pos += 3
            long_string = True
        else:
            quote = text[self.pos]
            self.pos += 1
            long_string = False
        chars = []
        while self.pos < n:
            ch = text[self.pos]
            if long_string:
                if text.startswith(quote, self.pos):
                    self.pos += 3
                    return "STRING", "".join(chars)
            elif ch == quote:
                self.pos += 1
                return "STRING", "".join(chars)
            if ch in "\r\n" and not long_string:
                self.error("SYNTAX_ERROR", start)
            if ch == "\\":
                chars.append(self._scan_escape(long_string))
                continue
            chars.append(ch)
            self.pos += 1
        self.error("SYNTAX_ERROR", start)

    def _scan_escape(self, long_string):
        text = self.text
        start = self.pos
        ch = text[self.pos + 1] if self.pos + 1 < self.n else ""
        simple = {"t": "\t", "b": "\b", "n": "\n", "r": "\r", "f": "\f",
                  '"': '"', "'": "'", "\\": "\\"}
        if ch in simple:
            self.pos += 2
            return simple[ch]
        if ch in ("u", "U"):
            return self._scan_uchar()
        if long_string and ch in "\r\n":
            if ch == "\r" and self.pos + 2 < self.n \
                    and text[self.pos + 2] == "\n":
                self.pos += 1
            self.pos += 1
            while self.pos < self.n and text[self.pos] in " \t":
                self.pos += 1
            return ""
        self.error("INVALID_ESCAPE", start)

    def _scan_number(self):
        text = self.text
        n = self.n
        start = self.pos
        if text[self.pos] in "+-":
            self.pos += 1
        digits_before = 0
        while self.pos < n and text[self.pos].isdigit():
            self.pos += 1
            digits_before += 1
        has_dot = False
        if self.pos < n and text[self.pos] == ".":
            after = text[self.pos + 1] if self.pos + 1 < n else ""
            if after.isdigit() or after in "eE":
                has_dot = True
                self.pos += 1
                while self.pos < n and text[self.pos].isdigit():
                    self.pos += 1
        if digits_before == 0 and not has_dot:
            self.error("SYNTAX_ERROR", start)
        kind = "INTEGER" if not has_dot else "DECIMAL"
        if self.pos < n and text[self.pos] in "eE":
            save = self.pos
            self.pos += 1
            if self.pos < n and text[self.pos] in "+-":
                self.pos += 1
            exp_digits = 0
            while self.pos < n and text[self.pos].isdigit():
                self.pos += 1
                exp_digits += 1
            if exp_digits:
                kind = "DOUBLE"
            else:
                self.pos = save
        return kind, text[start:self.pos]


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Parser:
    def __init__(self, source, base):
        self.lexer = Lexer(source)
        self.tokens = self.lexer.tokens()
        self.current = None
        self.base = base
        self.prefixes = {}
        self.blank_labels = {}
        self.blank_counter = 0
        self.triples = set()
        self.advance()

    def advance(self):
        try:
            self.current = next(self.tokens)
        except StopIteration:
            self.current = None
        except TurtleError:
            self.current = None
            raise

    def peek_kind(self):
        return self.current.kind if self.current is not None else "EOF"

    def fail_here(self, code="SYNTAX_ERROR"):
        if self.current is None:
            line, column = self.lexer.location(self.lexer.n)
        else:
            line, column = self.lexer.location(self.current.pos)
        raise TurtleError(code, line, column)

    def expect(self, kind):
        if self.peek_kind() != kind:
            self.fail_here()
        token = self.current
        self.advance()
        return token

    # -- blank nodes --------------------------------------------------------

    def blank_for_label(self, label):
        if label not in self.blank_labels:
            self.blank_labels[label] = self.blank_counter
            self.blank_counter += 1
        return "_:b%d" % self.blank_labels[label]

    def new_blank(self):
        label = "\x00anon%d" % self.blank_counter
        self.blank_labels[label] = self.blank_counter
        self.blank_counter += 1
        return "_:b%d" % self.blank_labels[label]

    # -- term resolution ----------------------------------------------------

    def resolve_iri_token(self, raw, token_pos):
        if raw == "":
            if self.base is None:
                line, column = self.lexer.location(token_pos)
                raise TurtleError("INVALID_IRI", line, column)
            resolved = self.base
        elif _split_iri(raw)[0] is not None:
            resolved = raw
        else:
            if self.base is None:
                line, column = self.lexer.location(token_pos)
                raise TurtleError("INVALID_IRI", line, column)
            resolved = resolve_iri(self.base, raw)
        bad_offset = iri_error_offset(resolved)
        if bad_offset is not None:
            # Map the resolved-IRI offset back onto the source token: the
            # IRI text starts one character after the opening '<'.
            mapped = min(bad_offset, len(raw))
            line, column = self.lexer.location(token_pos + 1 + mapped)
            raise TurtleError("INVALID_IRI", line, column)
        return resolved

    def resolve_pname(self, prefix, local):
        if prefix not in self.prefixes:
            self.fail_here("UNDEFINED_PREFIX")
        iri = self.prefixes[prefix] + local
        if not valid_absolute_iri(iri):
            self.fail_here("INVALID_IRI")
        return iri

    # -- grammar ------------------------------------------------------------

    def parse_document(self):
        while self.current is not None:
            kind = self.current.kind
            if kind == "@prefix":
                self.parse_turtle_prefix()
            elif kind == "@base":
                self.parse_turtle_base()
            elif kind == "PREFIX":
                self.parse_sparql_prefix()
            elif kind == "BASE":
                self.parse_sparql_base()
            else:
                self.parse_triples()

    def parse_turtle_prefix(self):
        directive = self.current
        self.advance()
        prefix, local = self.expect("PNAME").value
        if local != "":
            self.fail_here()
        iri_token = self.expect("IRI")
        self.expect(".")
        self._install_prefix(prefix, iri_token.value, directive.pos)

    def parse_sparql_prefix(self):
        directive = self.current
        self.advance()
        prefix, local = self.expect("PNAME").value
        if local != "":
            self.fail_here()
        iri_token = self.expect("IRI")
        if self.peek_kind() == ".":  # tolerate Turtle style terminator
            self.advance()
        self._install_prefix(prefix, iri_token.value, directive.pos)

    def _install_prefix(self, prefix, raw_iri, pos):
        self.prefixes[prefix] = self._directive_iri(raw_iri, pos)

    def parse_turtle_base(self):
        directive = self.current
        self.advance()
        iri_token = self.expect("IRI")
        self.expect(".")
        self._install_base(iri_token.value, directive.pos)

    def parse_sparql_base(self):
        directive = self.current
        self.advance()
        iri_token = self.expect("IRI")
        if self.peek_kind() == ".":  # tolerate Turtle style terminator
            self.advance()
        self._install_base(iri_token.value, directive.pos)

    def _install_base(self, raw_iri, pos):
        self.base = self._directive_iri(raw_iri, pos)

    def _directive_iri(self, raw_iri, pos):
        if _split_iri(raw_iri)[0] is not None:
            resolved = raw_iri
        else:
            if self.base is None:
                line, column = self.lexer.location(pos)
                raise TurtleError("INVALID_IRI", line, column)
            resolved = resolve_iri(self.base, raw_iri)
        if not valid_absolute_iri(resolved):
            line, column = self.lexer.location(pos)
            raise TurtleError("INVALID_IRI", line, column)
        return resolved

    def parse_triples(self):
        subject = self.parse_subject()
        self.parse_predicate_object_list(subject, allow_empty=False)
        self.expect(".")

    def parse_subject(self):
        token = self.current
        kind = token.kind
        if kind == "IRI":
            self.advance()
            return "IRI", self.resolve_iri_token(token.value, token.pos)
        if kind == "PNAME":
            self.advance()
            return "IRI", self.resolve_pname(*token.value)
        if kind == "BLANK":
            self.advance()
            return "IRI", self.blank_for_label(token.value)
        if kind == "[":
            return self.parse_blank_property_list()
        if kind == "(":
            return "IRI", self.parse_collection()
        self.fail_here()

    def parse_blank_property_list(self):
        self.expect("[")
        node = "IRI", self.new_blank()
        if self.peek_kind() != "]":
            self.parse_predicate_object_list(node, allow_empty=True)
        self.expect("]")
        return node

    def parse_predicate_object_list(self, subject, allow_empty):
        while True:
            while self.peek_kind() == ";":
                self.advance()
            if self.peek_kind() == "]":
                return
            if self.peek_kind() == ".":
                if allow_empty:
                    return
                self.fail_here()
            if self.peek_kind() == "EOF":
                self.fail_here()
            predicate = self.parse_verb()
            self.parse_object_list(subject, predicate)
            allow_empty = True

    def parse_verb(self):
        token = self.current
        kind = token.kind
        if kind == "A":
            self.advance()
            return "IRI", RDF_TYPE
        if kind == "IRI":
            self.advance()
            return "IRI", self.resolve_iri_token(token.value, token.pos)
        if kind == "PNAME":
            self.advance()
            return "IRI", self.resolve_pname(*token.value)
        self.fail_here()

    def parse_object_list(self, subject, predicate):
        while True:
            obj = self.parse_object()
            self.emit(subject, predicate, obj)
            if self.peek_kind() != ",":
                return
            self.advance()

    def parse_object(self):
        token = self.current
        kind = token.kind
        if kind == "IRI":
            self.advance()
            return "IRI", self.resolve_iri_token(token.value, token.pos)
        if kind == "PNAME":
            self.advance()
            return "IRI", self.resolve_pname(*token.value)
        if kind == "BLANK":
            self.advance()
            return "IRI", self.blank_for_label(token.value)
        if kind == "[":
            return self.parse_blank_property_list()
        if kind == "(":
            return "IRI", self.parse_collection()
        if kind == "STRING":
            return self.parse_literal()
        if kind in ("INTEGER", "DECIMAL", "DOUBLE"):
            self.advance()
            return "LIT", token.value, XSD + kind.lower(), None
        if kind == "BOOL":
            self.advance()
            return "LIT", "true" if token.value else "false", \
                XSD + "boolean", None
        self.fail_here()

    def parse_collection(self):
        self.expect("(")
        if self.peek_kind() == ")":
            self.advance()
            return RDF_NIL
        head = self.new_blank()
        current = head
        while True:
            element = self.parse_object()
            self.emit(("IRI", current), ("IRI", RDF_FIRST), element)
            if self.peek_kind() == ")":
                self.emit(("IRI", current), ("IRI", RDF_REST),
                          ("IRI", RDF_NIL))
                break
            # A terminator here means the collection was never closed.
            if self.peek_kind() in ("EOF", "."):
                self.fail_here()
            tail = self.new_blank()
            self.emit(("IRI", current), ("IRI", RDF_REST), ("IRI", tail))
            current = tail
        self.advance()  # consume ')'
        return head

    def parse_literal(self):
        token = self.expect("STRING")
        value = token.value
        if self.peek_kind() == "LANG":
            lang = self.current.value
            self.advance()
            return "LIT", value, None, lang
        if self.peek_kind() == "DTYPE":
            self.advance()
            dtype_token = self.current
            if dtype_token.kind == "IRI":
                self.advance()
                datatype = self.resolve_iri_token(dtype_token.value,
                                                   dtype_token.pos)
            elif dtype_token.kind == "PNAME":
                self.advance()
                datatype = self.resolve_pname(*dtype_token.value)
            else:
                self.fail_here()
            return "LIT", value, datatype, None
        return "LIT", value, None, None

    def emit(self, subject, predicate, obj):
        self.triples.add(
            "%s %s %s ." % (serialize_term(subject),
                            serialize_term(predicate),
                            serialize_term(obj)))


# ---------------------------------------------------------------------------
# N-Triples serialisation
# ---------------------------------------------------------------------------

def _nt_escape(text):
    out = []
    for ch in text:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < 0x20 or code == 0x7F:
            out.append("\\u%04X" % code)
        else:
            out.append(ch)
    return "".join(out)


def serialize_term(term):
    if term[0] == "IRI":
        return "<%s>" % term[1]
    value = _nt_escape(term[1])
    if term[3] is not None:
        return '"%s"@%s' % (value, term[3])
    if term[2] is not None:
        return '"%s"^^<%s>' % (value, term[2])
    return '"%s"' % value


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def parse(source, base=None):
    if base is not None and not valid_absolute_iri(base):
        return [], [{"code": "INVALID_IRI", "line": 1, "column": 1}]
    try:
        parser = Parser(source, base)
        parser.parse_document()
    except TurtleError as exc:
        return [], [{"code": exc.code, "line": exc.line,
                     "column": exc.column}]
    return sorted(parser.triples), []
