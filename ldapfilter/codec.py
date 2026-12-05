"""LDAP search filter toolkit.

Implements, with zero third-party dependencies:

* an RFC 4515 string filter parser (nested ``&``/``|``/``!``, equality,
  ordering, approx, presence, multi-segment substrings and extensible
  matches with ``:dn`` and matching-rule OIDs/names, including RFC 4515
  ``\\hex`` / ``\\x`` escaping);
* an RFC 4511 section 4.5.1 ASN.1 BER codec for the full ``Filter`` CHOICE
  (canonical definite-length encoding and a strict-enough decoder);
* a canonical RFC 4515 formatter used for BER round-trips;
* a Kleene three-valued (``TRUE``/``FALSE``/``UNDEFINED``) directory
  evaluator driven by an optional attribute schema.

AST node shapes produced by :func:`parse_filter` and :func:`decode_ber`
are identical:

``{"op": "and", "children": [...]}``
``{"op": "or", "children": [...]}``
``{"op": "not", "child": node}``
``{"op": "eq"|"ge"|"le"|"approx", "attr": str, "value": bytes}``
``{"op": "present", "attr": str}``
``{"op": "substr", "attr": str, "initial": bytes|None,
   "any": [bytes, ...], "final": bytes|None}``
``{"op": "ext", "attr": str|None, "dn": bool, "rule": str|None,
   "value": bytes}``
"""

import base64
import re

__all__ = [
    "LdapFilterError",
    "parse_filter",
    "format_filter",
    "encode_ber",
    "decode_ber",
    "evaluate_filter",
    "evaluate_case",
]

TRUE = "TRUE"
FALSE = "FALSE"
UNDEFINED = "UNDEFINED"

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")

# RFC 4511 section 4.5.1 Filter CHOICE context tags.
_TAG_AND = 0xA0          # [0] SET OF Filter (constructed)
_TAG_OR = 0xA1           # [1] SET OF Filter (constructed)
_TAG_NOT = 0xA2          # [2] Filter (constructed)
_TAG_EQ = 0xA3           # [3] AttributeValueAssertion (SEQUENCE)
_TAG_SUBSTR = 0xA4       # [4] SubstringFilter (SEQUENCE)
_TAG_GE = 0xA5           # [5] AttributeValueAssertion
_TAG_LE = 0xA6           # [6] AttributeValueAssertion
_TAG_PRESENT = 0x87      # [7] AttributeDescription (OCTET STRING)
_TAG_APPROX = 0xA8       # [8] AttributeValueAssertion
_TAG_EXT = 0xA9          # [9] MatchingRuleAssertion (SEQUENCE)

_TAG_OCTET_STRING = 0x04
_TAG_SEQUENCE = 0x30
_TAG_SUB_INITIAL = 0x80  # Substring.initial [0] AssertionValue
_TAG_SUB_ANY = 0x81      # Substring.any     [1] AssertionValue
_TAG_SUB_FINAL = 0x82    # Substring.final   [2] AssertionValue
_TAG_EXT_RULE = 0x81     # MatchingRuleAssertion.matchingRule [1]
_TAG_EXT_TYPE = 0x82     # MatchingRuleAssertion.type [2]
_TAG_EXT_VALUE = 0x83    # MatchingRuleAssertion.matchValue [3]
_TAG_EXT_DN = 0x84       # MatchingRuleAssertion.dnAttributes [4]

# Supported extensible matching rules (README contract); values are the
# internal comparison modes.
_RULE_MODES = {
    "2.5.13.2": "ignore",          # caseIgnoreMatch
    "caseignorematch": "ignore",
    "2.5.13.5": "exact",           # caseExactMatch
    "caseexactmatch": "exact",
    "2.5.13.14": "integer",         # integerMatch
    "integermatch": "integer",
    "2.5.13.17": "octet",          # octetStringMatch
    "octetstringmatch": "octet",
}

_DEFAULT_SPEC = {
    "syntax": "string",
    "case_exact": False,
    "ordering": True,
    "approx": True,
}


class LdapFilterError(ValueError):
    """Raised when a filter expression or BER encoding is invalid."""


# ---------------------------------------------------------------------------
# BER TLV primitives (RFC 4511 uses BER definite lengths)
# ---------------------------------------------------------------------------

def _encode_length(length):
    length = int(length)
    if length < 0:
        raise LdapFilterError("Negative BER length")
    if length < 0x80:
        return bytes((length,))
    raw = length.to_bytes(max(1, (length.bit_length() + 7) // 8), "big")
    if len(raw) > 4:
        raise LdapFilterError("BER length too large")
    return bytes((0x80 | len(raw),)) + raw


def _tlv(tag, content):
    if isinstance(content, str):
        content = content.encode("utf-8")
    content = bytes(content)
    return bytes((tag,)) + _encode_length(len(content)) + content


def _read_length(buf, pos):
    if pos >= len(buf):
        raise LdapFilterError("Truncated BER: missing length byte")
    first = buf[pos]
    pos += 1
    if first < 0x80:
        return first, pos
    count = first & 0x7F
    if count == 0:
        raise LdapFilterError("Indefinite BER length is not supported")
    if count > 4 or pos + count > len(buf):
        raise LdapFilterError("Invalid BER length")
    return int.from_bytes(buf[pos:pos + count], "big"), pos + count


def _read_tlv(buf, pos):
    """Read one TLV at ``pos``; return ``(tag, content_bytes, next_pos)``."""
    if pos >= len(buf):
        raise LdapFilterError("Truncated BER: missing tag byte")
    tag = buf[pos]
    length, content_start = _read_length(buf, pos + 1)
    end = content_start + length
    if end > len(buf):
        raise LdapFilterError("Truncated BER TLV")
    return tag, bytes(buf[content_start:end]), end


# ---------------------------------------------------------------------------
# RFC 4515 parser
# ---------------------------------------------------------------------------

_ATTR_START_RE = re.compile(r"[A-Za-z]")
_ATTR_CHAR_RE = re.compile(r"[A-Za-z0-9-]")
_MODIFIER_CHAR_RE = re.compile(r"[A-Za-z0-9.\-]")
_WHITESPACE = " \t\r\n"
_SPECIAL_ESCAPE_CHARS = frozenset("()*\\\x00")


class _FilterParser:
    """Recursive-descent parser for the RFC 4515 ``filter`` production."""

    def __init__(self, text):
        self.text = text
        self.length = len(text)
        self.pos = 0

    def fail(self, message):
        snippet = self.text[max(0, self.pos - 12):self.pos + 12]
        raise LdapFilterError(
            "%s (offset %d, near %r)" % (message, self.pos, snippet)
        )

    def skip_whitespace(self):
        while self.pos < self.length and self.text[self.pos] in _WHITESPACE:
            self.pos += 1

    def parse(self):
        self.skip_whitespace()
        node = self.parse_filter()
        self.skip_whitespace()
        if self.pos != self.length:
            self.fail("Trailing data after filter")
        return node

    def expect_char(self, char):
        if self.pos >= self.length or self.text[self.pos] != char:
            self.fail("Expected %r" % (char,))
        self.pos += 1

    def parse_filter(self):
        # filter = "(" filtercomp ")"
        self.expect_char("(")
        self.skip_whitespace()
        node = self.parse_filtercomp()
        self.skip_whitespace()
        self.expect_char(")")
        return node

    def parse_filtercomp(self):
        if self.pos >= self.length:
            self.fail("Unexpected end of filter")
        char = self.text[self.pos]
        if char == "&":
            return self.parse_and()
        if char == "|":
            return self.parse_or()
        if char == "!":
            return self.parse_not()
        return self.parse_item()

    def parse_and(self):
        # and = "&" filterlist ; filterlist = 1*filter
        self.pos += 1  # consume '&'
        children = []
        while True:
            self.skip_whitespace()
            if self.pos < self.length and self.text[self.pos] == "(":
                children.append(self.parse_filter())
            else:
                break
        if not children:
            self.fail("'&' boolean operator requires at least one filter")
        return {"op": "and", "children": children}

    def parse_or(self):
        self.pos += 1  # consume '|'
        children = []
        while True:
            self.skip_whitespace()
            if self.pos < self.length and self.text[self.pos] == "(":
                children.append(self.parse_filter())
            else:
                break
        if not children:
            self.fail("'|' boolean operator requires at least one filter")
        return {"op": "or", "children": children}

    def parse_not(self):
        # not = "!" filter
        self.pos += 1  # consume '!'
        self.skip_whitespace()
        child = self.parse_filter()
        return {"op": "not", "child": child}

    def read_attr_description(self):
        # AttributeDescription = AttributeType [";" option]...
        start = self.pos
        if self.pos >= self.length or not _ATTR_START_RE.match(self.text[self.pos]):
            self.fail("Expected an attribute description")
        self.pos += 1
        while self.pos < self.length and _ATTR_CHAR_RE.match(self.text[self.pos]):
            self.pos += 1
        while self.pos < self.length and self.text[self.pos] == ";":
            self.pos += 1
            if self.pos >= self.length or not _ATTR_CHAR_RE.match(self.text[self.pos]):
                self.fail("Expected an attribute option after ';'")
            while self.pos < self.length and _ATTR_CHAR_RE.match(self.text[self.pos]):
                self.pos += 1
        return self.text[start:self.pos]

    def read_modifier_token(self):
        start = self.pos
        while self.pos < self.length and _MODIFIER_CHAR_RE.match(self.text[self.pos]):
            self.pos += 1
        return self.text[start:self.pos]

    def decode_escape_at(self):
        """Decode a backslash escape at ``self.pos`` and advance past it."""
        if self.pos + 1 >= self.length:
            self.fail("Trailing backslash in assertion value")
        nxt = self.text[self.pos + 1]
        if (
            self.pos + 2 < self.length
            and nxt in _HEX_DIGITS
            and self.text[self.pos + 2] in _HEX_DIGITS
        ):
            byte = int(self.text[self.pos + 1:self.pos + 3], 16)
            self.pos += 3
            return bytes((byte,))
        if nxt in _SPECIAL_ESCAPE_CHARS:
            self.pos += 2
            return bytes((ord(nxt) & 0xFF,))
        self.fail("Invalid escape sequence '\\%s'" % nxt)

    def scan_assertion(self, split_stars):
        """Scan an assertion value up to the closing ``)`` of this filter.

        Returns a list of byte fragments split on unescaped ``*`` when
        ``split_stars`` is true (equality/substring context); otherwise a
        single-element list with unescaped ``*`` kept as literal bytes.
        """
        fragments = []
        current = bytearray()
        while self.pos < self.length:
            char = self.text[self.pos]
            if char == ")":
                break
            if char == "\\":
                current.extend(self.decode_escape_at())
                continue
            if char == "*":
                if split_stars:
                    fragments.append(bytes(current))
                    current = bytearray()
                    self.pos += 1
                    continue
                current.append(0x2A)
                self.pos += 1
                continue
            current.extend(char.encode("utf-8"))
            self.pos += 1
        if self.pos >= self.length:
            self.fail("Unterminated filter: missing closing ')'")
        fragments.append(bytes(current))
        return fragments

    def parse_item(self):
        # item = simple / present / substring / extensible
        attr = None
        if self.pos < self.length and self.text[self.pos] != ":":
            attr = self.read_attr_description()

        # Extensible-match header modifiers: (":dn" / ":" rule)... then ":=".
        dn_attributes = False
        matching_rule = None
        modifiers_seen = False
        extensible = False
        while self.pos < self.length and self.text[self.pos] == ":":
            if self.pos + 1 < self.length and self.text[self.pos + 1] == "=":
                self.pos += 2  # consume the ':=' operator
                extensible = True
                break
            self.pos += 1  # consume the modifier introducer ':'
            token = self.read_modifier_token()
            if not token:
                self.fail("Empty extensible-match modifier")
            modifiers_seen = True
            if token.lower() == "dn":
                dn_attributes = True
            else:
                # A matching rule is an OID (2.5.13.5) or a rule descriptor.
                matching_rule = token

        if extensible:
            # Extensible match: matchValue is an assertion value; '*' is data.
            fragments = self.scan_assertion(split_stars=False)
            return {
                "op": "ext",
                "attr": attr,
                "dn": dn_attributes,
                "rule": matching_rule,
                "value": fragments[0],
            }

        if modifiers_seen:
            self.fail("':dn' / matching-rule modifiers require the ':=' operator")

        # Plain operators: '=' (equality/present/substring), '>=', '<=', '~='.
        if self.pos >= self.length:
            self.fail("Missing filter operator")
        operator_char = self.text[self.pos]
        two_char = self.text[self.pos:self.pos + 2]
        if two_char == ">=":
            op = "ge"
            self.pos += 2
        elif two_char == "<=":
            op = "le"
            self.pos += 2
        elif two_char == "~=":
            op = "approx"
            self.pos += 2
        elif operator_char == "=":
            op = "eq"
            self.pos += 1
        else:
            self.fail("Unsupported filter operator at %r" % operator_char)

        fragments = self.scan_assertion(split_stars=(op == "eq"))

        if op == "eq":
            # present = attr "=" "*"  (exactly one unescaped wildcard)
            if len(fragments) == 2 and fragments[0] == b"" and fragments[1] == b"":
                return {"op": "present", "attr": attr}
            if len(fragments) > 1:
                return self.build_substring_node(attr, fragments)
            return {"op": "eq", "attr": attr, "value": fragments[0]}

        if len(fragments) != 1:
            self.fail("A '*' wildcard is only valid in an equality/substring item")
        return {"op": op, "attr": attr, "value": fragments[0]}

    @staticmethod
    def build_substring_node(attr, fragments):
        # fragments = f0 '*' f1 '*' ... '*' fk
        # RFC 4515 substr = [initial] any [final], any = '*' *(value '*').
        initial = fragments[0] if fragments[0] else None
        any_values = list(fragments[1:-1])
        final = fragments[-1] if fragments[-1] else None
        return {
            "op": "substr",
            "attr": attr,
            "initial": initial,
            "any": any_values,
            "final": final,
        }


def parse_filter(text):
    """Parse an RFC 4515 filter string into an AST node."""
    if not isinstance(text, str):
        raise LdapFilterError("Filter must be a string")
    return _FilterParser(text).parse()


# ---------------------------------------------------------------------------
# Canonical RFC 4515 formatting (BER round-trip rendering)
# ---------------------------------------------------------------------------

def escape_assertion_bytes(value):
    """Render assertion bytes canonically per the README contract.

    ASCII controls (``<0x20``, ``0x7f``), the RFC metacharacters
    ``(`` ``)`` ``*`` ``\\`` and any octet that is not part of valid UTF-8
    are emitted as lowercase ``\\xx`` escapes; valid UTF-8 text is emitted
    raw.
    """
    if isinstance(value, str):
        value = value.encode("utf-8")
    value = bytes(value)
    out = []
    i = 0
    while i < len(value):
        byte = value[i]
        if (
            byte < 0x20
            or byte == 0x7F
            or byte in (0x28, 0x29, 0x2A, 0x5C)  # ( ) * \
        ):
            out.append("\\%02x" % byte)
            i += 1
        elif byte < 0x80:
            out.append(chr(byte))
            i += 1
        else:
            decoded = None
            width = 0
            for width_candidate in (2, 3, 4):
                if i + width_candidate <= len(value):
                    try:
                        decoded = value[i:i + width_candidate].decode("utf-8")
                        width = width_candidate
                        break
                    except UnicodeDecodeError:
                        continue
            if decoded is not None:
                out.append(decoded)
                i += width
            else:
                out.append("\\%02x" % byte)
                i += 1
    return "".join(out)


def format_filter(node):
    """Render an AST node as a canonical parenthesised RFC 4515 filter."""
    if not isinstance(node, dict):
        raise LdapFilterError("Filter node must be a dict")
    op = node.get("op")

    if op == "and":
        body = "".join(format_filter(child) for child in node["children"])
        return "(&" + body + ")"
    if op == "or":
        body = "".join(format_filter(child) for child in node["children"])
        return "(|" + body + ")"
    if op == "not":
        return "(!" + format_filter(node["child"]) + ")"

    attr = node.get("attr")
    attr_text = "" if attr is None else str(attr)

    if op == "present":
        return "(%s=*)" % attr_text

    if op in ("eq", "ge", "le", "approx"):
        symbol = {"eq": "=", "ge": ">=", "le": "<=", "approx": "~="}[op]
        return "(%s%s%s)" % (attr_text, symbol, escape_assertion_bytes(node["value"]))

    if op == "substr":
        rendered = ""
        if node.get("initial") is not None:
            rendered += escape_assertion_bytes(node["initial"])
        rendered += "*"
        for piece in node.get("any", []):
            rendered += escape_assertion_bytes(piece) + "*"
        if node.get("final") is not None:
            rendered += escape_assertion_bytes(node["final"])
        return "(%s=%s)" % (attr_text, rendered)

    if op == "ext":
        head = attr_text
        if node.get("dn"):
            head += ":dn"
        rule = node.get("rule")
        if rule:
            head += ":" + str(rule)
        return "(%s:=%s)" % (head, escape_assertion_bytes(node["value"]))

    raise LdapFilterError("Cannot format filter node with op=%r" % (op,))


# ---------------------------------------------------------------------------
# RFC 4511 section 4.5.1 BER encoding / decoding
# ---------------------------------------------------------------------------

def _octet_string(value):
    return _tlv(_TAG_OCTET_STRING, value)


def encode_ber(node):
    """Encode a filter AST node as a canonical definite-length BER Filter."""
    if not isinstance(node, dict):
        raise LdapFilterError("Filter node must be a dict")
    op = node.get("op")

    if op in ("eq", "ge", "le", "approx"):
        tag = {
            "eq": _TAG_EQ,
            "ge": _TAG_GE,
            "le": _TAG_LE,
            "approx": _TAG_APPROX,
        }[op]
        body = _octet_string(node["attr"]) + _octet_string(node["value"])
        return _tlv(tag, body)

    if op == "present":
        return _tlv(_TAG_PRESENT, str(node["attr"]).encode("utf-8"))

    if op == "and":
        body = b"".join(encode_ber(child) for child in node["children"])
        return _tlv(_TAG_AND, body)

    if op == "or":
        body = b"".join(encode_ber(child) for child in node["children"])
        return _tlv(_TAG_OR, body)

    if op == "not":
        return _tlv(_TAG_NOT, encode_ber(node["child"]))

    if op == "substr":
        body = _octet_string(str(node["attr"]).encode("utf-8"))
        substrings = b""
        if node.get("initial") is not None:
            substrings += _tlv(_TAG_SUB_INITIAL, node["initial"])
        for piece in node.get("any", []):
            substrings += _tlv(_TAG_SUB_ANY, piece)
        if node.get("final") is not None:
            substrings += _tlv(_TAG_SUB_FINAL, node["final"])
        body += _tlv(_TAG_SEQUENCE, substrings)
        return _tlv(_TAG_SUBSTR, body)

    if op == "ext":
        # MatchingRuleAssertion SEQUENCE order:
        # matchingRule [1], type [2], matchValue [3], dnAttributes [4].
        body = b""
        if node.get("rule"):
            body += _tlv(_TAG_EXT_RULE, str(node["rule"]).encode("utf-8"))
        if node.get("attr"):
            body += _tlv(_TAG_EXT_TYPE, str(node["attr"]).encode("utf-8"))
        body += _tlv(_TAG_EXT_VALUE, node["value"])
        if node.get("dn"):
            # BOOLEAN TRUE in canonical BER is content byte 0x01.
            body += _tlv(_TAG_EXT_DN, b"\x01")
        return _tlv(_TAG_EXT, body)

    raise LdapFilterError("Cannot BER-encode filter node with op=%r" % (op,))


def _decode_ava(content):
    """Decode an AttributeValueAssertion SEQUENCE content."""
    pos = 0
    attr_tag, attr_content, pos = _read_tlv(content, pos)
    if attr_tag != _TAG_OCTET_STRING:
        raise LdapFilterError("AttributeValueAssertion: expected attribute OCTET STRING")
    value_tag, value_content, pos = _read_tlv(content, pos)
    if value_tag != _TAG_OCTET_STRING:
        raise LdapFilterError("AttributeValueAssertion: expected assertion OCTET STRING")
    if pos != len(content):
        raise LdapFilterError("AttributeValueAssertion has trailing bytes")
    try:
        attr = attr_content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise LdapFilterError("Attribute description is not valid UTF-8") from exc
    return {"attr": attr, "value": bytes(value_content)}


def _decode_filter_list(content):
    children = []
    pos = 0
    while pos < len(content):
        tag, child_content, pos = _read_tlv(content, pos)
        children.append(_decode_filter_tlv(tag, child_content))
    return children


def _decode_substring(content):
    pos = 0
    type_tag, type_content, pos = _read_tlv(content, pos)
    if type_tag != _TAG_OCTET_STRING:
        raise LdapFilterError("SubstringFilter: expected type OCTET STRING")
    seq_tag, seq_content, pos = _read_tlv(content, pos)
    if seq_tag != _TAG_SEQUENCE:
        raise LdapFilterError("SubstringFilter: expected substrings SEQUENCE")
    if pos != len(content):
        raise LdapFilterError("SubstringFilter has trailing bytes")
    try:
        attr = type_content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise LdapFilterError("Substring type is not valid UTF-8") from exc

    initial = None
    any_values = []
    final = None
    sub_pos = 0
    while sub_pos < len(seq_content):
        tag, piece, sub_pos = _read_tlv(seq_content, sub_pos)
        if tag == _TAG_SUB_INITIAL:
            initial = bytes(piece)
        elif tag == _TAG_SUB_ANY:
            any_values.append(bytes(piece))
        elif tag == _TAG_SUB_FINAL:
            final = bytes(piece)
        else:
            raise LdapFilterError("SubstringFilter: unexpected Substring tag 0x%02x" % tag)
    return {
        "op": "substr",
        "attr": attr,
        "initial": initial,
        "any": any_values,
        "final": final,
    }


def _decode_extensible(content):
    rule = None
    attr = None
    value = None
    dn = False
    pos = 0
    while pos < len(content):
        tag, piece, pos = _read_tlv(content, pos)
        if tag == _TAG_EXT_RULE:
            try:
                rule = piece.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise LdapFilterError("matchingRule is not valid UTF-8") from exc
        elif tag == _TAG_EXT_TYPE:
            try:
                attr = piece.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise LdapFilterError("extensible type is not valid UTF-8") from exc
        elif tag == _TAG_EXT_VALUE:
            value = bytes(piece)
        elif tag == _TAG_EXT_DN:
            if len(piece) != 1:
                raise LdapFilterError("dnAttributes BOOLEAN must have one content byte")
            dn = piece[0] != 0x00
        else:
            raise LdapFilterError(
                "MatchingRuleAssertion: unexpected tag 0x%02x" % tag
            )
    if value is None:
        raise LdapFilterError("MatchingRuleAssertion is missing matchValue")
    return {"op": "ext", "attr": attr, "dn": dn, "rule": rule, "value": value}


def _decode_filter_tlv(tag, content):
    if tag == _TAG_EQ:
        ava = _decode_ava(content)
        return {"op": "eq", **ava}
    if tag == _TAG_GE:
        ava = _decode_ava(content)
        return {"op": "ge", **ava}
    if tag == _TAG_LE:
        ava = _decode_ava(content)
        return {"op": "le", **ava}
    if tag == _TAG_APPROX:
        ava = _decode_ava(content)
        return {"op": "approx", **ava}
    if tag == _TAG_PRESENT:
        try:
            attr = content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise LdapFilterError("present attribute is not valid UTF-8") from exc
        return {"op": "present", "attr": attr}
    if tag == _TAG_AND:
        return {"op": "and", "children": _decode_filter_list(content)}
    if tag == _TAG_OR:
        return {"op": "or", "children": _decode_filter_list(content)}
    if tag == _TAG_NOT:
        child_tag, child_content, end = _read_tlv(content, 0)
        if end != len(content):
            raise LdapFilterError("not filter has trailing bytes")
        return {"op": "not", "child": _decode_filter_tlv(child_tag, child_content)}
    if tag == _TAG_SUBSTR:
        return _decode_substring(content)
    if tag == _TAG_EXT:
        return _decode_extensible(content)
    raise LdapFilterError("Unsupported BER filter tag 0x%02x" % tag)


def decode_ber(data):
    """Decode a BER-encoded RFC 4511 ``Filter`` value into an AST node."""
    if isinstance(data, str):
        try:
            data = bytes.fromhex(data)
        except ValueError as exc:
            raise LdapFilterError("ber_hex is not valid hexadecimal") from exc
    if not isinstance(data, (bytes, bytearray)):
        raise LdapFilterError("BER data must be bytes or a hex string")
    data = bytes(data)
    tag, content, end = _read_tlv(data, 0)
    if end != len(data):
        raise LdapFilterError("Trailing bytes after BER filter")
    return _decode_filter_tlv(tag, content)


# ---------------------------------------------------------------------------
# Directory data helpers (entries / schema / DN RDNs)
# ---------------------------------------------------------------------------

def _schema_map(schema):
    if schema is None:
        return None
    if not isinstance(schema, dict):
        raise LdapFilterError("schema must be a JSON object")
    normalized = {}
    for key, spec in schema.items():
        normalized[str(key).lower()] = spec if isinstance(spec, dict) else {}
    return normalized


def _base_attribute(attr):
    """Lower-cased attribute type without options (``;lang``)."""
    if attr is None:
        return None
    return str(attr).split(";", 1)[0].strip().lower()


def _value_to_bytes(value):
    if isinstance(value, dict):
        if "b64" in value:
            try:
                return base64.b64decode(value["b64"])
            except Exception as exc:  # binascii.Error / ValueError
                raise LdapFilterError("Invalid base64 attribute value") from exc
        raise LdapFilterError("Unsupported attribute value object: %r" % (value,))
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    return str(value).encode("utf-8")


def _candidate_values(entry, attr_lower):
    """All byte values of the entry's attribute matching ``attr_lower``."""
    result = []
    attrs = entry.get("attrs", {}) if isinstance(entry, dict) else {}
    if not isinstance(attrs, dict):
        return result
    for key, raw_values in attrs.items():
        if _base_attribute(key) == attr_lower:
            sequence = raw_values if isinstance(raw_values, list) else [raw_values]
            for raw in sequence:
                result.append(_value_to_bytes(raw))
    return result


def _all_candidate_values(entry):
    result = []
    attrs = entry.get("attrs", {}) if isinstance(entry, dict) else {}
    if isinstance(attrs, dict):
        for raw_values in attrs.values():
            sequence = raw_values if isinstance(raw_values, list) else [raw_values]
            for raw in sequence:
                result.append(_value_to_bytes(raw))
    return result


def _split_escaped(text, separator):
    """Split a DN string on ``separator`` respecting backslash escapes."""
    parts = []
    buffer = []
    i = 0
    n = len(text)
    while i < n:
        char = text[i]
        if char == "\\" and i + 1 < n:
            if (
                i + 2 < n
                and text[i + 1] in _HEX_DIGITS
                and text[i + 2] in _HEX_DIGITS
            ):
                buffer.append(text[i:i + 3])
                i += 3
            else:
                buffer.append(text[i:i + 2])
                i += 2
            continue
        if char == separator:
            parts.append("".join(buffer))
            buffer = []
            i += 1
            continue
        buffer.append(char)
        i += 1
    parts.append("".join(buffer))
    return parts


def _dn_unescape_value(text):
    """Unescape an RFC 4514 DN attribute value into raw bytes."""
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1]
    out = bytearray()
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "\\" and i + 1 < n:
            if (
                i + 2 < n
                and text[i + 1] in _HEX_DIGITS
                and text[i + 2] in _HEX_DIGITS
            ):
                out.append(int(text[i + 1:i + 3], 16))
                i += 3
            else:
                out.append(ord(text[i + 1]) & 0xFF)
                i += 2
        else:
            out.extend(text[i].encode("utf-8"))
            i += 1
    return bytes(out)


def _dn_rdn_values(dn, attr_lower):
    """Parse RDN pairs from a DN and return matching value bytes.

    With ``attr_lower is None`` every RDN value is returned.  Multi-valued
    RDNs (``cn=a+ou=b``) and escaped separators (``\\,`` / ``\\2c``) are
    handled.
    """
    if not isinstance(dn, str) or not dn:
        return []
    result = []
    for rdn in _split_escaped(dn, ","):
        for pair in _split_escaped(rdn, "+"):
            if "=" not in pair:
                continue
            key, _, raw_value = pair.partition("=")
            key = key.strip().lower()
            if attr_lower is None or key == attr_lower:
                result.append(_dn_unescape_value(raw_value))
    return result


def _as_text(raw):
    """Decode assertion/attribute bytes as text for string comparison."""
    try:
        return bytes(raw).decode("utf-8")
    except UnicodeDecodeError:
        return bytes(raw).decode("latin-1")


def _parse_integer(raw):
    return int(_as_text(raw).strip())


def _approx_normalize(raw):
    """Approx-match normalization: case-fold and drop ASCII non-alphanumerics."""
    folded = _as_text(raw).casefold()
    return "".join(
        char for char in folded
        if ord(char) >= 0x80 or char.isalnum()
    )


def _string_equal(candidate, target, case_exact):
    if case_exact:
        return bytes(candidate) == bytes(target)
    return _as_text(candidate).lower() == _as_text(target).lower()


def _resolve_rule_mode(rule, spec):
    """Map an extensible-match rule to a comparison mode.

    Returns ``None`` for unknown rules or rules incompatible with the
    attribute's declared syntax (which yields UNDEFINED).
    """
    syntax = spec.get("syntax", "string") if isinstance(spec, dict) else "string"
    if not rule:
        if syntax == "integer":
            return "integer"
        if syntax == "octet":
            return "octet"
        return "exact" if spec.get("case_exact") else "ignore"
    mode = _RULE_MODES.get(str(rule).strip().lower())
    if mode is None:
        return None
    if mode == "integer" and syntax != "integer":
        return None
    if mode == "octet" and syntax != "octet":
        return None
    if mode in ("ignore", "exact") and syntax in ("integer", "octet"):
        return None
    return mode


def _aggregate(candidates, predicate):
    """Existential aggregation of per-value boolean comparisons."""
    indeterminate = False
    for candidate in candidates:
        try:
            matched = predicate(candidate)
        except Exception:
            # A value that cannot be interpreted (e.g. a non-integer for an
            # integer assertion) makes the leaf UNDEFINED unless another
            # candidate already matched.
            indeterminate = True
            continue
        if matched:
            return TRUE
    return UNDEFINED if indeterminate else FALSE


def _order_compare(operator, candidate, target, spec):
    syntax = spec.get("syntax", "string")
    if syntax == "integer":
        left = _parse_integer(candidate)
        right = _parse_integer(target)
    elif syntax == "octet":
        left = bytes(candidate)
        right = bytes(target)
    else:
        left = _as_text(candidate)
        right = _as_text(target)
        if not spec.get("case_exact", False):
            left = left.lower()
            right = right.lower()
    if operator == "ge":
        return left >= right
    return left <= right


def _build_substring_regex(node, case_exact):
    """Build an anchored regex from the RFC substring triple (text mode)."""
    pattern = ["^"]
    if node.get("initial") is None:
        pattern.append(".*")  # leading wildcard of `any`
    else:
        pattern.append(re.escape(_as_text(node["initial"])))
        pattern.append(".*")
    for piece in node.get("any", []):
        pattern.append(re.escape(_as_text(piece)))
        pattern.append(".*")
    if node.get("final") is not None:
        pattern.append(re.escape(_as_text(node["final"])))
    pattern.append("$")
    flags = re.DOTALL
    if not case_exact:
        flags |= re.IGNORECASE
    return re.compile("".join(pattern), flags)


def _build_substring_bytes_regex(node):
    """Byte-wise anchored regex for octet-string substring matching."""
    pattern = [b"^"]
    if node.get("initial") is None:
        pattern.append(b".*")
    else:
        pattern.append(re.escape(bytes(node["initial"])))
        pattern.append(b".*")
    for piece in node.get("any", []):
        pattern.append(re.escape(bytes(piece)))
        pattern.append(b".*")
    if node.get("final") is not None:
        pattern.append(re.escape(bytes(node["final"])))
    pattern.append(b"$")
    return re.compile(b"".join(pattern), re.DOTALL)


# ---------------------------------------------------------------------------
# Three-valued evaluation (Kleene logic)
# ---------------------------------------------------------------------------

def _and3(values):
    if any(value == FALSE for value in values):
        return FALSE
    if any(value == UNDEFINED for value in values):
        return UNDEFINED
    return TRUE


def _or3(values):
    if any(value == TRUE for value in values):
        return TRUE
    if any(value == UNDEFINED for value in values):
        return UNDEFINED
    return FALSE


def _not3(value):
    if value == TRUE:
        return FALSE
    if value == FALSE:
        return TRUE
    return UNDEFINED


def _evaluate_leaf(node, entry, schema_map):
    op = node.get("op")

    if op == "present":
        attr = _base_attribute(node.get("attr"))
        if schema_map is not None and attr not in schema_map:
            return UNDEFINED
        return TRUE if _candidate_values(entry, attr) else FALSE

    attr = _base_attribute(node.get("attr")) if node.get("attr") else None

    # Schema-driven attribute lookup.  When a schema is supplied, every
    # attribute not declared in it evaluates to UNDEFINED; without a schema
    # every attribute uses the default case-insensitive string spec.
    if attr is not None:
        if schema_map is not None and attr not in schema_map:
            return UNDEFINED
        spec = schema_map[attr] if schema_map is not None else _DEFAULT_SPEC
    else:
        spec = _DEFAULT_SPEC

    target = node.get("value")

    if op == "eq":
        candidates = _candidate_values(entry, attr)
        syntax = spec.get("syntax", "string")
        if syntax == "integer":
            return _aggregate(
                candidates,
                lambda candidate: _parse_integer(candidate) == _parse_integer(target),
            )
        if syntax == "octet":
            return _aggregate(
                candidates, lambda candidate: bytes(candidate) == bytes(target)
            )
        case_exact = bool(spec.get("case_exact", False))
        return _aggregate(
            candidates, lambda candidate: _string_equal(candidate, target, case_exact)
        )

    if op == "approx":
        candidates = _candidate_values(entry, attr)
        if spec.get("approx", True):
            return _aggregate(
                candidates,
                lambda candidate: _approx_normalize(candidate)
                == _approx_normalize(target),
            )
        # approx disabled in schema: fall back to ordinary equality.
        case_exact = bool(spec.get("case_exact", False))
        return _aggregate(
            candidates, lambda candidate: _string_equal(candidate, target, case_exact)
        )

    if op in ("ge", "le"):
        if not spec.get("ordering", True):
            return UNDEFINED
        candidates = _candidate_values(entry, attr)
        return _aggregate(
            candidates,
            lambda candidate: _order_compare(op, candidate, target, spec),
        )

    if op == "substr":
        candidates = _candidate_values(entry, attr)
        if spec.get("syntax", "string") == "octet":
            regex = _build_substring_bytes_regex(node)
            return _aggregate(
                candidates, lambda candidate: regex.match(bytes(candidate)) is not None
            )
        case_exact = bool(spec.get("case_exact", False))
        regex = _build_substring_regex(node, case_exact)
        return _aggregate(
            candidates, lambda candidate: regex.match(_as_text(candidate)) is not None
        )

    if op == "ext":
        mode = _resolve_rule_mode(node.get("rule"), spec)
        if mode is None:
            # Unknown matching rule, or rule/syntax incompatibility.
            return UNDEFINED
        if attr is not None:
            candidates = _candidate_values(entry, attr)
        else:
            candidates = _all_candidate_values(entry)
        if node.get("dn"):
            candidates = candidates + _dn_rdn_values(entry.get("dn", ""), attr)
        if mode == "integer":
            return _aggregate(
                candidates,
                lambda candidate: _parse_integer(candidate) == _parse_integer(target),
            )
        if mode == "octet":
            return _aggregate(
                candidates, lambda candidate: bytes(candidate) == bytes(target)
            )
        return _aggregate(
            candidates,
            lambda candidate: _string_equal(candidate, target, mode == "exact"),
        )

    raise LdapFilterError("Cannot evaluate filter node with op=%r" % (op,))


def evaluate_filter(node, entry, schema=None):
    """Evaluate a filter AST against one directory entry.

    Returns one of ``"TRUE"``, ``"FALSE"`` or ``"UNDEFINED"`` using Kleene
    three-valued logic for the boolean combinators.
    """
    if not isinstance(node, dict):
        raise LdapFilterError("Filter node must be a dict")
    if not isinstance(entry, dict):
        raise LdapFilterError("Entry must be a dict")
    schema_map = _schema_map(schema)

    op = node.get("op")
    if op == "and":
        values = [
            evaluate_filter(child, entry, schema_map)
            for child in node["children"]
        ]
        return _and3(values)
    if op == "or":
        values = [
            evaluate_filter(child, entry, schema_map)
            for child in node["children"]
        ]
        return _or3(values)
    if op == "not":
        return _not3(evaluate_filter(node["child"], entry, schema_map))
    return _evaluate_leaf(node, entry, schema_map)


def evaluate_case(case):
    """Run one CLI fixture case and return the JSON-serializable report."""
    name = "case"
    try:
        if not isinstance(case, dict):
            raise LdapFilterError("Case file must contain a JSON object")
        name = str(case.get("name", "case"))

        has_filter = case.get("filter") is not None
        has_ber_hex = case.get("ber_hex") is not None
        if not has_filter and not has_ber_hex:
            raise LdapFilterError("Case must provide 'filter' and/or 'ber_hex'")

        node_from_text = parse_filter(case["filter"]) if has_filter else None
        ber_from_text = encode_ber(node_from_text) if has_filter else None

        node_from_ber = None
        ber_from_ber = None
        if has_ber_hex:
            try:
                raw_ber = bytes.fromhex(str(case["ber_hex"]))
            except ValueError as exc:
                raise LdapFilterError("Invalid ber_hex: %s" % exc) from exc
            node_from_ber = decode_ber(raw_ber)
            ber_from_ber = encode_ber(node_from_ber)

        if has_filter and has_ber_hex:
            if ber_from_text != ber_from_ber:
                raise LdapFilterError(
                    "Supplied 'filter' and 'ber_hex' do not match"
                )
            node = node_from_ber
            ber = ber_from_text
        elif has_filter:
            # Exercise the BER round-trip for the evaluated/canonical node.
            node = decode_ber(ber_from_text)
            ber = ber_from_text
        else:
            node = node_from_ber
            ber = ber_from_ber

        schema = case.get("schema")
        entries = case.get("entries")
        if entries is None:
            entries = []
        if not isinstance(entries, list):
            raise LdapFilterError("Case 'entries' must be a list")

        evaluations = {}
        for entry in entries:
            dn = str(entry.get("dn", "")) if isinstance(entry, dict) else ""
            evaluations[dn] = evaluate_filter(node, entry, schema)

        return {
            "name": name,
            "valid": True,
            "error": None,
            "ber_hex": ber.hex(),
            "roundtrip_filter": format_filter(node),
            "evaluations": evaluations,
            "matched_dns": [
                dn for dn, result in evaluations.items() if result == TRUE
            ],
        }
    except Exception as exc:  # report every failure per the output contract
        return {
            "name": name,
            "valid": False,
            "error": str(exc),
            "ber_hex": None,
            "roundtrip_filter": None,
            "evaluations": {},
            "matched_dns": [],
        }
