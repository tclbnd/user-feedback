"""RFC 8288 Web Linking Link header tokenizer and parameter codecs.

Zero third-party dependencies.  Implements multi-header merging with
angle-bracket isolation, link-param token/quoted-string parsing, the
RFC 8288 section 3.3 duplicate-attribute policy, relation splitting with
registered/extension case handling, and RFC 8187 ext-value codecs.
"""

import re
import string

__all__ = [
    "LinkParseError",
    "decode_ext_value",
    "encode_ext_value",
    "normalize_rel",
    "normalize_rel_set",
    "parse_raw_links",
    "SINGLE_VALUED_PARAMS",
]


class LinkParseError(ValueError):
    """Raised when a Link header (or case description) is malformed."""


# RFC 8288 section 3.3: single-valued target attributes; first wins.
SINGLE_VALUED_PARAMS = frozenset(
    ("rel", "anchor", "media", "title", "title*", "type")
)

# RFC 8288 section 2.2.1: registered relation types are relation-type tokens
# and are case-insensitive; extension relation types are URIs (case-sensitive).
_REGISTERED_REL = re.compile(r"^[A-Za-z][A-Za-z0-9.\-]*$")
_WHITESPACE = re.compile(r"[\t ]+")

# RFC 7230 token characters.
_TOKEN_CHARS = set("!#$%&'*+-.^_`|~" + string.digits + string.ascii_letters)
# Bare parameter values in Link headers are commonly richer than strict HTTP
# tokens (e.g. type=application/json, anchor=#frag): they run until the next
# delimiter or whitespace.  This is the "token / relaxed-token" character set.
_VALUE_CHARS = _TOKEN_CHARS | set("/()[]:<>@?")
# RFC 8187 section 3.2.1 attr-char.
_ATTR_CHARS = set("!#$&+-.^_`|~" + string.digits + string.ascii_letters)
_HEX = set(string.hexdigits)


def normalize_rel(token):
    """Lowercase a registered relation type; keep extension URIs intact."""
    if _REGISTERED_REL.match(token):
        return token.lower()
    return token


def normalize_rel_set(raw):
    """Split a rel value on ASCII whitespace and normalize each relation.

    Duplicates collapse while first-seen order is preserved.  An empty or
    whitespace-only value yields an empty list (the owning link is then
    discarded per RFC 8288 section 3.3).
    """
    if not isinstance(raw, str):
        return []
    seen = []
    for part in _WHITESPACE.split(raw.strip()):
        if not part:
            continue
        rel = normalize_rel(part)
        if rel not in seen:
            seen.append(rel)
    return seen


def decode_ext_value(raw):
    """Decode an RFC 8187 ext-value body.

    The argument is the raw value following title*= without surrounding
    quotes (ext-values never use double quotes).  Returns
    (decoded_text, language) or None when the value is malformed, uses an
    unsupported charset, or contains illegal characters/bytes.
    """
    if not isinstance(raw, str) or not raw:
        return None
    parts = raw.split("'")
    if len(parts) != 3:
        return None
    charset, language, value_chars = parts
    if not charset or not re.fullmatch(r"[A-Za-z0-9!#$%&+\-^_`{}~]+", charset):
        return None
    charset_l = charset.lower()
    if charset_l in ("utf-8", "utf8"):
        encoding = "utf-8"
    elif charset_l in ("iso-8859-1", "latin-1", "latin1"):
        encoding = "iso-8859-1"
    else:
        return None
    # Language may be empty; otherwise it must be a token-ish BCP 47 tag.
    if language and not re.fullmatch(r"[A-Za-z0-9\-]+", language):
        return None
    # Percent-decode while validating the attr-char / %HH grammar.
    out = bytearray()
    i = 0
    n = len(value_chars)
    while i < n:
        ch = value_chars[i]
        if ch == "%":
            if (
                i + 2 >= n
                or value_chars[i + 1] not in _HEX
                or value_chars[i + 2] not in _HEX
            ):
                return None
            try:
                out.append(int(value_chars[i + 1:i + 3], 16))
            except ValueError:
                return None
            i += 3
            continue
        if ch not in _ATTR_CHARS:
            return None
        out.extend(ch.encode("ascii"))
        i += 1
    try:
        text = bytes(out).decode(encoding)
    except UnicodeDecodeError:
        return None
    return text, (language or None)


def encode_ext_value(text, lang=None):
    """Encode text as an RFC 8187 value-chars payload (UTF-8, uppercase hex).

    Only the value-chars portion is returned; the UTF-8'lang' prefix is added
    by the serializer.  lang is accepted for API symmetry but does not affect
    the payload.
    """
    out = []
    for byte in str(text).encode("utf-8"):
        ch = chr(byte)
        if byte < 0x80 and ch in _ATTR_CHARS:
            out.append(ch)
        else:
            out.append("%{:02X}".format(byte))
    return "".join(out)


def _read_quoted(text, start):
    """Read a quoted-string starting at the opening quote; return (value, i)."""
    i = start + 1
    chars = []
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            if i + 1 >= n:
                raise LinkParseError("unterminated escape in quoted-string")
            nxt = text[i + 1]
            if nxt in (" ", "\t") or not (0x21 <= ord(nxt) <= 0x7E):
                raise LinkParseError(
                    "invalid escaped character in quoted-string"
                )
            chars.append(nxt)
            i += 2
        elif ch == '"':
            return "".join(chars), i + 1
        elif ch in ("\r", "\n"):
            raise LinkParseError("raw CR/LF inside quoted-string")
        else:
            chars.append(ch)
            i += 1
    raise LinkParseError("unterminated quoted-string")


def _read_param(text, start):
    """Parse one link-param starting at start; return ((name, value), i)."""
    n = len(text)
    i = start
    name_start = i
    while i < n and text[i] in _TOKEN_CHARS:
        i += 1
    name = text[name_start:i]
    if not name:
        raise LinkParseError("missing or malformed parameter name")
    # Be lenient about OWS before '='.
    while i < n and text[i] in (" ", "\t"):
        i += 1
    if i < n and text[i] == "=":
        i += 1
        while i < n and text[i] in (" ", "\t"):
            i += 1
        if i < n and text[i] == '"':
            value, i = _read_quoted(text, i)
        else:
            v_start = i
            while i < n and text[i] in _VALUE_CHARS:
                i += 1
            value = "" if i == v_start else text[v_start:i]
    else:
        # Valueless parameter: represented as an empty string.
        value = ""
    # OWS then a mandatory delimiter or end of header.
    while i < n and text[i] in (" ", "\t"):
        i += 1
    if i < n and text[i] not in (";", ","):
        raise LinkParseError("malformed parameter syntax")
    return (name.lower(), value), i


def parse_raw_links(headers):
    """Tokenize one or more Link header values into raw link records.

    Returns a list of {"raw_target": str, "params": [(name, value), ...]}
    with lowercased parameter names.  Duplicate parameters stay ordered; the
    RFC 8288 section 3.3 duplicate policy is applied by the resolver layer.
    """
    if isinstance(headers, str):
        text = headers
    elif isinstance(headers, list) and all(
        isinstance(x, str) for x in headers
    ):
        # HTTP #rule: multiple header field values merge with comma + OWS.
        text = ", ".join(h for h in headers if h != "")
    else:
        raise LinkParseError(
            "headers must be a string or a list of strings"
        )

    links = []
    i = 0
    n = len(text)
    while i < n:
        while i < n and text[i] in (" ", "\t"):
            i += 1
        if i >= n:
            break
        if text[i] == ",":
            # Empty list element: skipped per the HTTP #rule.
            i += 1
            continue
        if text[i] != "<":
            raise LinkParseError("link value must begin with '<uri-ref>'")
        end = text.find(">", i + 1)
        if end == -1:
            raise LinkParseError("unclosed '<uri-ref>'")
        raw_target = text[i + 1:end]
        if "<" in raw_target:
            raise LinkParseError("nested '<' in '<uri-ref>'")
        if not raw_target:
            raise LinkParseError("empty '<uri-ref>'")
        i = end + 1
        while i < n and text[i] in (" ", "\t"):
            i += 1
        params = []
        while i < n and text[i] == ";":
            i += 1
            while i < n and text[i] in (" ", "\t"):
                i += 1
            if i >= n:
                raise LinkParseError("dangling ';' without parameter")
            param, i = _read_param(text, i)
            params.append(param)
        links.append({"raw_target": raw_target, "params": params})
        if i < n:
            if text[i] == ",":
                i += 1
                continue
            raise LinkParseError("expected ',' between link values")
    return links

