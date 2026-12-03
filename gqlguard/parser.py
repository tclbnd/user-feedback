"""Zero-dependency GraphQL lexer and recursive-descent parser.

Implements the lexical and syntactic grammar described in README.md:

* insignificant whitespace (including BOM), commas and ``#`` line comments;
* punctuators including ``! $ & ( ) ... : = @ [ ] { | }``;
* strict ``IntValue`` / ``FloatValue`` scanning;
* ordinary strings with the GraphQL escape set (and surrogate pairs);
* block strings with triple quotes, CRLF normalization and common-indent
  stripping per the project rules;
* operations (shorthand and explicit, with variable definitions), fragments,
  fields with aliases/directives/arguments/selection sets, fragment spreads
  and inline fragments, and all literal value forms (variables, lists,
  objects, enums, scalars).
"""


class GraphQLSyntaxError(ValueError):
    """Raised when a GraphQL document cannot be lexed or parsed."""


_NAME_START = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_"
)
_NAME_CHAR = _NAME_START | frozenset("0123456789")
_WHITESPACE = frozenset(" \t\r\n﻿")
_PUNCTUATORS = frozenset("!$&(){}[]:=@|")
_SIMPLE_ESCAPES = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}
_HEX = frozenset("0123456789abcdefABCDEF")


def _is_name_start(ch):
    return ch in _NAME_START


def _is_name_char(ch):
    return ch in _NAME_CHAR


def _is_digit(ch):
    return "0" <= ch <= "9"


def _scan_ordinary_string(doc, pos):
    """Scan a quoted string starting at the opening quote (``pos``).

    Returns ``(token, new_pos)`` with the decoded string value.
    """
    n = len(doc)
    pos += 1  # opening quote
    out = []
    while pos < n:
        ch = doc[pos]
        if ch == '"':
            return {"kind": "STRING", "value": "".join(out)}, pos + 1
        if ch in "\r\n":
            raise GraphQLSyntaxError("unterminated string: unescaped line break")
        if ch != "\\":
            out.append(ch)
            pos += 1
            continue
        # Escape sequence.
        pos += 1
        if pos >= n:
            raise GraphQLSyntaxError("unterminated string: dangling escape")
        esc = doc[pos]
        if esc in _SIMPLE_ESCAPES:
            out.append(_SIMPLE_ESCAPES[esc])
            pos += 1
            continue
        if esc == "u":
            hex_digits = doc[pos + 1:pos + 5]
            if len(hex_digits) != 4 or any(h not in _HEX for h in hex_digits):
                raise GraphQLSyntaxError("invalid unicode escape in string")
            code = int(hex_digits, 16)
            pos += 5  # skip 'u' plus four hex digits
            if 0xD800 <= code <= 0xDBFF:
                # High surrogate: combine with an immediately following low pair.
                if doc[pos:pos + 2] == "\\u":
                    low_hex = doc[pos + 2:pos + 6]
                    if len(low_hex) == 4 and all(h in _HEX for h in low_hex):
                        low = int(low_hex, 16)
                        if 0xDC00 <= low <= 0xDFFF:
                            code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
                            pos += 6
            out.append(chr(code))
            continue
        raise GraphQLSyntaxError(f"invalid string escape sequence '\\{esc}'")
    raise GraphQLSyntaxError("unterminated string")


def _block_string_value(raw):
    """Normalize a block-string body per the README rules.

    Normalize CRLF/CR to LF; compute the minimum leading space/tab count over
    non-blank lines starting at line 2 (raw split index >= 1); strip that
    common indent from lines 2+; trim leading/trailing blank lines; join.
    """
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")

    common_indent = None
    for line in lines[1:]:
        if line.strip() == "":
            continue
        indent = 0
        while indent < len(line) and line[indent] in " \t":
            indent += 1
        if common_indent is None or indent < common_indent:
            common_indent = indent

    if common_indent:
        stripped = [lines[0]]
        for line in lines[1:]:
            stripped.append(line[common_indent:] if len(line) >= common_indent else "")
        lines = stripped

    while lines and lines[0].strip() == "":
        lines.pop(0)
    while lines and lines[-1].strip() == "":
        lines.pop()
    return "\n".join(lines)


def _scan_block_string(doc, pos):
    """Scan a triple-quoted block string; ``pos`` is the first quote."""
    n = len(doc)
    pos += 3  # opening triple quote
    content_start = pos
    while pos < n:
        if doc[pos] == "\\" and doc[pos + 1:pos + 4] == '"""':
            # The only block-string escape: backslash + triple quote -> """.
            pos += 4
            continue
        if doc[pos:pos + 3] == '"""':
            raw = doc[content_start:pos]
            value = _block_string_value(raw.replace('\\"""', '"""'))
            return {"kind": "STRING", "value": value}, pos + 3
        pos += 1
    raise GraphQLSyntaxError("unterminated block string")


def _scan_number(doc, pos):
    """Scan an IntValue/FloatValue, enforcing the strict number grammar."""
    n = len(doc)
    start = pos
    if doc[pos] == "-":
        pos += 1
    if pos >= n or not _is_digit(doc[pos]):
        raise GraphQLSyntaxError(f"invalid number at position {start}")

    if doc[pos] == "0":
        pos += 1
        if pos < n and _is_digit(doc[pos]):
            raise GraphQLSyntaxError("invalid number: leading zero is not allowed")
    else:
        while pos < n and _is_digit(doc[pos]):
            pos += 1

    kind = "INT"
    if pos < n and doc[pos] == ".":
        if pos + 1 >= n or not _is_digit(doc[pos + 1]):
            raise GraphQLSyntaxError("invalid float: expected digits after '.'")
        pos += 1
        while pos < n and _is_digit(doc[pos]):
            pos += 1
        kind = "FLOAT"

    if pos < n and doc[pos] in "eE":
        exp_pos = pos + 1
        if exp_pos < n and doc[exp_pos] in "+-":
            exp_pos += 1
        if exp_pos >= n or not _is_digit(doc[exp_pos]):
            raise GraphQLSyntaxError("invalid float: malformed exponent")
        pos = exp_pos
        while pos < n and _is_digit(doc[pos]):
            pos += 1
        kind = "FLOAT"

    if pos < n and _is_name_start(doc[pos]):
        raise GraphQLSyntaxError(
            "invalid number: digit immediately followed by a name character"
        )

    text = doc[start:pos]
    value = float(text) if kind == "FLOAT" else int(text)
    return {"kind": kind, "value": value}, pos


def tokenize(document):
    """Lex a GraphQL document into ``{"kind", "value"}`` token dicts.

    The final token is always ``{"kind": "EOF", "value": None}``.
    """
    if not isinstance(document, str):
        raise GraphQLSyntaxError("document must be a string")

    tokens = []
    pos = 0
    n = len(document)
    while pos < n:
        ch = document[pos]

        if ch in _WHITESPACE:
            pos += 1
            continue
        if ch == ",":
            # Comma is insignificant punctuation.
            pos += 1
            continue
        if ch == "#":
            while pos < n and document[pos] not in "\r\n":
                pos += 1
            continue

        if ch == '"':
            if document[pos:pos + 3] == '"""':
                token, pos = _scan_block_string(document, pos)
            else:
                token, pos = _scan_ordinary_string(document, pos)
            tokens.append(token)
            continue

        if ch == "-" or _is_digit(ch):
            token, pos = _scan_number(document, pos)
            tokens.append(token)
            continue

        if _is_name_start(ch):
            start = pos
            pos += 1
            while pos < n and _is_name_char(document[pos]):
                pos += 1
            tokens.append({"kind": "NAME", "value": document[start:pos]})
            continue

        if ch == ".":
            if document[pos:pos + 3] == "...":
                tokens.append({"kind": "PUNCT", "value": "..."})
                pos += 3
                continue
            raise GraphQLSyntaxError(f"unexpected character '.' at position {pos}")

        if ch in _PUNCTUATORS:
            tokens.append({"kind": "PUNCT", "value": ch})
            pos += 1
            continue

        raise GraphQLSyntaxError(f"unexpected character {ch!r} at position {pos}")

    tokens.append({"kind": "EOF", "value": None})
    return tokens


class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.index = 0

    # -- token helpers -----------------------------------------------------

    def cur(self):
        return self.tokens[min(self.index, len(self.tokens) - 1)]

    def advance(self):
        token = self.cur()
        self.index += 1
        return token

    def at_punct(self, value):
        token = self.cur()
        return token["kind"] == "PUNCT" and token["value"] == value

    def at_name(self, value=None):
        token = self.cur()
        return token["kind"] == "NAME" and (value is None or token["value"] == value)

    def describe(self, token=None):
        token = token or self.cur()
        if token["kind"] == "EOF":
            return "EOF"
        if token["kind"] == "PUNCT":
            return repr(token["value"])
        return f"{token['kind']}({token['value']!r})"

    def expect_punct(self, value):
        token = self.cur()
        if not (token["kind"] == "PUNCT" and token["value"] == value):
            raise GraphQLSyntaxError(
                f"expected {value!r}, got {self.describe(token)}"
            )
        self.index += 1
        return token

    def expect_name(self):
        token = self.cur()
        if token["kind"] != "NAME":
            raise GraphQLSyntaxError(f"expected a name, got {self.describe(token)}")
        self.index += 1
        return token["value"]

    def expect_keyword(self, keyword):
        token = self.cur()
        if token["kind"] != "NAME" or token["value"] != keyword:
            raise GraphQLSyntaxError(
                f"expected keyword {keyword!r}, got {self.describe(token)}"
            )
        self.index += 1
        return keyword

    # -- document ----------------------------------------------------------

    def parse_document(self):
        if self.cur()["kind"] == "EOF":
            raise GraphQLSyntaxError(
                "document must contain at least one definition"
            )
        definitions = []
        while self.cur()["kind"] != "EOF":
            if self.at_punct("{"):
                definitions.append(self._parse_operation(shorthand=True))
            elif self.at_name() and self.cur()["value"] in (
                "query",
                "mutation",
                "subscription",
            ):
                definitions.append(self._parse_operation(shorthand=False))
            elif self.at_name("fragment"):
                definitions.append(self._parse_fragment())
            else:
                raise GraphQLSyntaxError(
                    f"unexpected token {self.describe()}"
                )
        return {"kind": "Document", "definitions": definitions}

    # -- operations ---------------------------------------------------------

    def _parse_operation(self, shorthand):
        if shorthand:
            operation_type = "query"
            name = None
        else:
            operation_type = self.advance()["value"]
            name = None
            if self.cur()["kind"] == "NAME":
                name = self.advance()["value"]

        variables = (
            self._parse_variable_definitions() if self.at_punct("(") else []
        )
        directives = self._parse_directives()
        selection_set = self._parse_selection_set()
        return {
            "kind": "OperationDefinition",
            "operation": operation_type,
            "name": name,
            "variables": variables,
            "directives": directives,
            "selection_set": selection_set,
        }

    def _parse_variable_definitions(self):
        self.expect_punct("(")
        definitions = []
        seen = set()
        while not self.at_punct(")"):
            if self.cur()["kind"] == "EOF":
                raise GraphQLSyntaxError("unterminated variable definitions")
            self.expect_punct("$")
            var_name = self.expect_name()
            if var_name in seen:
                raise GraphQLSyntaxError(f"duplicate variable ${var_name}")
            seen.add(var_name)
            self.expect_punct(":")
            var_type = self._parse_type()
            default = None
            if self.at_punct("="):
                self.advance()
                default = self._parse_value(allow_variable=False)
            directives = self._parse_directives()
            definitions.append(
                {
                    "name": var_name,
                    "type": var_type,
                    "default": default,
                    "directives": directives,
                }
            )
        self.expect_punct(")")
        return definitions

    def _parse_type(self):
        if self.at_punct("["):
            self.advance()
            inner = self._parse_type()
            self.expect_punct("]")
            type_ref = f"[{inner}]"
        else:
            type_ref = self.expect_name()
        if self.at_punct("!"):
            self.advance()
            type_ref = f"{type_ref}!"
        return type_ref

    # -- fragments ---------------------------------------------------------

    def _parse_fragment(self):
        self.expect_keyword("fragment")
        fragment_name = self.expect_name()
        if fragment_name == "on":
            raise GraphQLSyntaxError("fragment name must not be 'on'")
        self.expect_keyword("on")
        type_condition = self.expect_name()
        directives = self._parse_directives()
        selection_set = self._parse_selection_set()
        return {
            "kind": "FragmentDefinition",
            "name": fragment_name,
            "type_condition": type_condition,
            "directives": directives,
            "selection_set": selection_set,
        }

    # -- directives and arguments ------------------------------------------

    def _parse_directives(self):
        directives = []
        while self.at_punct("@"):
            self.advance()
            directive_name = self.expect_name()
            arguments = (
                self._parse_arguments() if self.at_punct("(") else {}
            )
            directives.append(
                {"kind": "Directive", "name": directive_name, "arguments": arguments}
            )
        return directives

    def _parse_arguments(self):
        self.expect_punct("(")
        arguments = {}
        while not self.at_punct(")"):
            if self.cur()["kind"] == "EOF":
                raise GraphQLSyntaxError("unterminated argument list")
            arg_name = self.expect_name()
            if arg_name in arguments:
                raise GraphQLSyntaxError(f"duplicate argument '{arg_name}'")
            self.expect_punct(":")
            arguments[arg_name] = self._parse_value()
        self.expect_punct(")")
        return arguments

    # -- values ------------------------------------------------------------

    def _parse_value(self, allow_variable=True):
        token = self.cur()
        kind = token["kind"]

        if kind == "PUNCT":
            if token["value"] == "$":
                if not allow_variable:
                    raise GraphQLSyntaxError(
                        "variable references are not allowed in variable "
                        "default values"
                    )
                self.advance()
                var_name = self.expect_name()
                return {"kind": "variable", "value": var_name}
            if token["value"] == "[":
                return self._parse_list()
            if token["value"] == "{":
                return self._parse_object()
            raise GraphQLSyntaxError(
                f"unexpected token {self.describe()} in value"
            )

        if kind == "NAME":
            self.advance()
            if token["value"] == "true":
                return {"kind": "bool", "value": True}
            if token["value"] == "false":
                return {"kind": "bool", "value": False}
            if token["value"] == "null":
                return {"kind": "null", "value": None}
            return {"kind": "enum", "value": token["value"]}

        if kind == "INT":
            self.advance()
            return {"kind": "int", "value": token["value"]}
        if kind == "FLOAT":
            self.advance()
            return {"kind": "float", "value": token["value"]}
        if kind == "STRING":
            self.advance()
            return {"kind": "string", "value": token["value"]}

        raise GraphQLSyntaxError(f"unexpected token {self.describe()} in value")

    def _parse_list(self):
        self.expect_punct("[")
        values = []
        while not self.at_punct("]"):
            if self.cur()["kind"] == "EOF":
                raise GraphQLSyntaxError("unterminated list value")
            values.append(self._parse_value())
        self.expect_punct("]")
        return {"kind": "list", "value": values}

    def _parse_object(self):
        self.expect_punct("{")
        obj = {}
        while not self.at_punct("}"):
            if self.cur()["kind"] == "EOF":
                raise GraphQLSyntaxError("unterminated object value")
            key = self.expect_name()
            if key in obj:
                raise GraphQLSyntaxError(f"duplicate object key '{key}'")
            self.expect_punct(":")
            obj[key] = self._parse_value()
        self.expect_punct("}")
        return {"kind": "object", "value": obj}

    # -- selections --------------------------------------------------------

    def _parse_selection_set(self):
        self.expect_punct("{")
        items = []
        while not self.at_punct("}"):
            if self.cur()["kind"] == "EOF":
                raise GraphQLSyntaxError("unclosed selection set")
            items.append(self._parse_selection())
        self.expect_punct("}")
        if not items:
            raise GraphQLSyntaxError("selection set must not be empty")
        return items

    def _parse_selection(self):
        if self.at_punct("..."):
            self.advance()
            token = self.cur()

            # Inline fragment with an explicit type condition: ... on Type ...
            if token["kind"] == "NAME" and token["value"] == "on":
                self.advance()
                type_condition = self.expect_name()
                directives = self._parse_directives()
                selection_set = self._parse_selection_set()
                return {
                    "kind": "InlineFragment",
                    "type_condition": type_condition,
                    "directives": directives,
                    "selection_set": selection_set,
                }

            # Named fragment spread: ... Name directives?
            if token["kind"] == "NAME":
                fragment_name = self.advance()["value"]
                if fragment_name == "on":
                    raise GraphQLSyntaxError("fragment name must not be 'on'")
                directives = self._parse_directives()
                return {
                    "kind": "FragmentSpread",
                    "name": fragment_name,
                    "directives": directives,
                }

            # Inline fragment without a type condition: ... directives? { ... }
            directives = self._parse_directives()
            selection_set = self._parse_selection_set()
            return {
                "kind": "InlineFragment",
                "type_condition": None,
                "directives": directives,
                "selection_set": selection_set,
            }

        # Field: (alias :)? name args? directives? selectionSet?
        first = self.expect_name()
        alias = None
        field_name = first
        if self.at_punct(":"):
            self.advance()
            alias = first
            field_name = self.expect_name()

        arguments = self._parse_arguments() if self.at_punct("(") else {}
        directives = self._parse_directives()
        selection_set = (
            self._parse_selection_set() if self.at_punct("{") else None
        )

        return {
            "kind": "Field",
            "alias": alias,
            "name": field_name,
            "arguments": arguments,
            "directives": directives,
            "selection_set": selection_set,
        }


def parse_document(document):
    """Lex and parse a GraphQL document into the gqlguard AST dict."""
    return _Parser(tokenize(document)).parse_document()
