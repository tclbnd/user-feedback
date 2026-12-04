"""RFC 6350 / RFC 6868 vCard 4.0 parser and canonical serializer.

The module exposes three public entry points:

* :func:`parse_vcards` -- unfold, lex, validate and decode one (or many)
  vCard 4.0 cards found in a single text.  Always returns a result dict with
  an ``ok`` flag and a stable ``error_code`` instead of raising for vCard
  content problems.
* :func:`canonicalize_vcards` -- parse, validate, normalize ordering/encoding
  and re-fold the cards at the 75 UTF-8 byte boundary.
* :func:`run_operations` -- run a list of checker operations.

Only the Python standard library is used.
"""

import re

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

VERSION = "4.0"
MAX_LINE_BYTES = 75
# A continuation physical line starts with one folding whitespace, so the
# payload chunk of a continuation may use at most 74 bytes.
CONTINUATION_PAYLOAD_BYTES = MAX_LINE_BYTES - 1
DEFAULT_PREF_RANK = 101

#: Structured properties with a fixed number of ``;`` separated segments,
#: every segment being a list of ``,`` separated sub-items.
STRUCTURED_SEGMENTS = {"N": 5, "ADR": 7}

#: Properties whose value is a flat list of ``,`` separated items.
LIST_PROPERTIES = {"CATEGORIES", "NICKNAME"}

_PREF_RE = re.compile(r"[0-9]+\Z")


class VCardError(Exception):
    """A recoverable vCard validation/lexing error carrying a stable code."""

    def __init__(self, code, message=""):
        super().__init__(message or code)
        self.code = code


# ---------------------------------------------------------------------------
# Line unfolding (RFC 6350 section 3.2)
# ---------------------------------------------------------------------------

def unfold_lines(text):
    """Unfold a vCard text into logical content lines.

    A line break (``\\r\\n`` or ``\\n``; a lone ``\\r`` is accepted too)
    immediately followed by a single space or horizontal tab is a folding
    boundary: the line break *and exactly that one* leading whitespace
    character are removed.  Any further leading whitespace is preserved as
    part of the content.  Non-folding line breaks terminate a logical line.
    """
    lines = []
    buf = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\r" or ch == "\n":
            if ch == "\r" and i + 1 < n and text[i + 1] == "\n":
                i += 2  # consume CRLF
            else:
                i += 1  # consume LF (or lone CR)
            if i < n and text[i] in (" ", "\t"):
                # Folding continuation: drop the newline and the single
                # mandatory fold whitespace, keep scanning the same line.
                i += 1
                continue
            lines.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
        i += 1
    lines.append("".join(buf))
    return lines


def _is_blank(line):
    return line.strip() == ""


# ---------------------------------------------------------------------------
# RFC 6868 parameter encoding
# ---------------------------------------------------------------------------

def rfc6868_decode(value):
    """Decode RFC 6868 parameter escaping.

    ``^n`` -> LF, ``^^`` -> ``^``, ``^'`` -> ``"``.  Any other ``^x``
    sequence is preserved literally (caret kept, following char processed
    normally).
    """
    out = []
    i = 0
    n = len(value)
    while i < n:
        ch = value[i]
        if ch == "^" and i + 1 < n:
            nxt = value[i + 1]
            if nxt == "n":
                out.append("\n")
                i += 2
            elif nxt == "^":
                out.append("^")
                i += 2
            elif nxt == "'":
                out.append('"')
                i += 2
            else:
                # Unknown escape: keep the caret literally.
                out.append(ch)
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def rfc6868_encode(value):
    """Encode a decoded parameter value with RFC 6868 escapes."""
    # Escape the caret first so newly introduced escape carets are not
    # double-escaped by the subsequent replacements.
    return (
        value.replace("^", "^^")
        .replace('"', "^'")
        .replace("\n", "^n")
    )


# ---------------------------------------------------------------------------
# RFC 6350 property-value text escaping
# ---------------------------------------------------------------------------

def unescape_text(value):
    """Decode RFC 6350 text escapes (``\\n``/``\\N``, ``\\,``, ``\\;``,
    ``\\\\``).  Unknown backslash sequences are kept verbatim."""
    out = []
    i = 0
    n = len(value)
    while i < n:
        ch = value[i]
        if ch == "\\" and i + 1 < n:
            nxt = value[i + 1]
            if nxt in ("n", "N"):
                out.append("\n")
            elif nxt == ",":
                out.append(",")
            elif nxt == ";":
                out.append(";")
            elif nxt == "\\":
                out.append("\\")
            else:
                out.append(ch)
                out.append(nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def escape_text(value):
    """Encode a decoded property value back to RFC 6350 escaped text."""
    out = []
    for ch in value:
        if ch == "\\":
            out.append("\\\\")
        elif ch == ",":
            out.append("\\,")
        elif ch == ";":
            out.append("\\;")
        elif ch == "\n":
            out.append("\\n")
        else:
            out.append(ch)
    return "".join(out)


def split_escaped(value, separator):
    """Split on ``separator`` while honouring RFC 6350 backslash escapes.

    A backslash followed by any character is treated as an escaped pair and
    therefore never exposes the separator.  This also handles ``\\\\,``
    correctly: the doubled backslash is one escaped backslash and the
    following comma remains a real separator.
    """
    parts = []
    buf = []
    i = 0
    n = len(value)
    while i < n:
        ch = value[i]
        if ch == "\\" and i + 1 < n:
            buf.append(value[i:i + 2])
            i += 2
            continue
        if ch == separator:
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


# ---------------------------------------------------------------------------
# Content-line lexical analysis
# ---------------------------------------------------------------------------

def _find_value_separator(line):
    """Return the index of the first colon outside double quotes."""
    in_quotes = False
    for i, ch in enumerate(line):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ":" and not in_quotes:
            return i
    return -1


def _split_head(head):
    """Split the ``[group.]NAME;PARAM=VAL...`` head on semicolons that are
    not inside double-quoted parameter values."""
    parts = []
    buf = []
    in_quotes = False
    for ch in head:
        if ch == '"':
            in_quotes = not in_quotes
            buf.append(ch)
        elif ch == ";" and not in_quotes:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if in_quotes:
        raise VCardError("MALFORMED_PARAM", "unterminated double quote in parameters")
    parts.append("".join(buf))
    return parts


def _parse_parameter_values(raw):
    """Parse the raw right-hand side of one parameter.

    Unquoted text is split on commas into a value list; a double-quoted
    span is a single value (commas/semicolons/colons inside it are
    protected).  Several quoted/bare comma-separated items may appear in
    one parameter (e.g. ``TYPE="work","home"``).  Every resulting value is
    RFC 6868 decoded.
    """
    values = []
    buf = []
    in_quotes = False
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == '"':
            in_quotes = not in_quotes
            i += 1
            continue
        if ch == "," and not in_quotes:
            values.append(rfc6868_decode("".join(buf)))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    if in_quotes:
        raise VCardError("MALFORMED_PARAM", "unterminated double-quoted parameter value")
    values.append(rfc6868_decode("".join(buf)))
    return values


def parse_content_line(line):
    """Parse one unfolded content line into a dict::

        {"group": str|None, "name": str, "params": {NAME: [values]},
         "value": str}

    Parameter names are upper-cased; group names are lower-cased.  Parameter
    values are RFC 6868 decoded and always represented as lists (duplicate
    parameter names are merged by the caller via ``params``).
    """
    sep = _find_value_separator(line)
    if sep < 0:
        raise VCardError("MALFORMED_LINE", f"content line has no ':' separator: {line!r}")

    head = line[:sep]
    value_raw = line[sep + 1:]

    head_parts = _split_head(head)
    if not head_parts or not head_parts[0]:
        raise VCardError("MALFORMED_LINE", f"empty property name in line: {line!r}")

    name_token = head_parts[0]
    if "." in name_token:
        group_token, name_token = name_token.split(".", 1)
        group = group_token.lower() if group_token else None
    else:
        group = None
    name = name_token.upper()
    if not name:
        raise VCardError("MALFORMED_LINE", f"empty property name in line: {line!r}")

    params = {}
    for param in head_parts[1:]:
        if "=" not in param:
            raise VCardError("MALFORMED_PARAM", f"parameter lacks '=': {param!r}")
        pname, praw = param.split("=", 1)
        pname = pname.upper()
        if not pname:
            raise VCardError("MALFORMED_PARAM", f"empty parameter name in: {param!r}")
        try:
            pvalues = _parse_parameter_values(praw)
        except VCardError:
            raise
        params.setdefault(pname, []).extend(pvalues)

    return {"group": group, "name": name, "params": params, "value": value_raw}


# ---------------------------------------------------------------------------
# Property-value decoding
# ---------------------------------------------------------------------------

def decode_property_value(name, raw_value):
    """Decode a raw property value according to its property type."""
    if name in STRUCTURED_SEGMENTS:
        segment_count = STRUCTURED_SEGMENTS[name]
        segments = split_escaped(raw_value, ";")
        decoded = []
        for segment in segments:
            decoded.append([
                unescape_text(item)
                for item in split_escaped(segment, ",")
            ])
        # Missing trailing segments are padded with empty sub-item lists.
        while len(decoded) < segment_count:
            decoded.append([])
        return decoded

    if name in LIST_PROPERTIES:
        return [unescape_text(item) for item in split_escaped(raw_value, ",")]

    return unescape_text(raw_value)


# ---------------------------------------------------------------------------
# Card validation / assembly
# ---------------------------------------------------------------------------

def _extract_pref(params):
    """Validate a PREF parameter and return its integer rank, or None."""
    if "PREF" not in params:
        return None
    values = params["PREF"]
    if len(values) != 1:
        raise VCardError("INVALID_PREF", "PREF must be a single integer in 1..100")
    text = values[0]
    if not _PREF_RE.match(text):
        raise VCardError("INVALID_PREF", f"PREF must be an integer in 1..100: {text!r}")
    pref = int(text)
    if not 1 <= pref <= 100:
        raise VCardError("INVALID_PREF", f"PREF must be in 1..100: {text!r}")
    return pref


def _select_fn(properties):
    """Pick the FN scalar with the highest preference.

    ``PREF`` values are ranks where 1 is the most preferred and a missing
    PREF ranks after every explicit value (101).  Ties keep the first
    occurrence.
    """
    best_value = ""
    best_key = None
    for index, prop in enumerate(properties):
        if prop["name"] != "FN":
            continue
        rank = prop["pref"] if prop["pref"] is not None else DEFAULT_PREF_RANK
        key = (rank, index)
        if best_key is None or key < best_key:
            best_key = key
            best_value = prop["value"]
    return best_value


def _build_card(parsed_lines):
    """Turn parsed content lines into the public card model and validate it."""
    properties = []
    version_count = 0
    version_value = None

    for line in parsed_lines:
        if line["name"] == "VERSION":
            # VERSION is reported on the card itself and emitted as the
            # canonical header; it is not part of the sorted property list.
            version_count += 1
            version_value = unescape_text(line["value"])
            continue

        pref = _extract_pref(line["params"])
        value = decode_property_value(line["name"], line["value"])
        properties.append({
            "group": line["group"],
            "name": line["name"],
            "params": line["params"],
            "pref": pref,
            "value": value,
        })

    # Exactly one VERSION:4.0 is required; anything else is unsupported.
    if version_count != 1 or version_value != VERSION:
        raise VCardError(
            "UNSUPPORTED_VERSION",
            f"expected exactly one VERSION:{VERSION}, got "
            f"count={version_count} value={version_value!r}",
        )

    # At least one non-empty FN scalar is required.
    has_fn = any(
        prop["name"] == "FN" and isinstance(prop["value"], str) and prop["value"] != ""
        for prop in properties
    )
    if not has_fn:
        raise VCardError("MISSING_FN", "card must contain at least one non-empty FN")

    return {
        "version": VERSION,
        "fn": _select_fn(properties),
        "properties": properties,
    }


def _read_card(lines, begin_index):
    """Read a card starting at the BEGIN:VCARD line.

    Returns ``(card, next_index)`` where ``next_index`` points just after
    the closing END:VCARD line.
    """
    n = len(lines)
    parsed_lines = []
    i = begin_index + 1  # skip BEGIN:VCARD

    while i < n:
        line = lines[i]
        if _is_blank(line):
            i += 1
            continue

        parsed = parse_content_line(line)

        if parsed["name"] == "BEGIN":
            raise VCardError("NESTED_CARD", "nested BEGIN:VCARD is not allowed")
        if parsed["name"] == "END":
            if parsed["value"].strip().upper() != "VCARD":
                raise VCardError(
                    "MALFORMED_CARD", f"unexpected END value: {parsed['value']!r}"
                )
            card = _build_card(parsed_lines)
            return card, i + 1

        parsed_lines.append(parsed)
        i += 1

    raise VCardError("UNCLOSED_CARD", "card is missing its END:VCARD line")


def _parse_all(text):
    """Parse every card in ``text`` into validated card models."""
    if not isinstance(text, str):
        raise VCardError("INVALID_INPUT", "vCard text must be a string")

    lines = unfold_lines(text)
    cards = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        if _is_blank(line):
            i += 1
            continue

        first = parse_content_line(line)
        if first["name"] == "BEGIN" and first["value"].strip().upper() == "VCARD":
            card, i = _read_card(lines, i)
            cards.append(card)
            continue

        raise VCardError(
            "UNEXPECTED_CONTENT", f"non-blank content outside a VCARD card: {line!r}"
        )

    if not cards:
        raise VCardError("NO_VCARD", "text contains no BEGIN:VCARD card")

    return cards


# ---------------------------------------------------------------------------
# Serialization / canonicalization
# ---------------------------------------------------------------------------

def _serialize_parameter(name, values):
    """Serialize one parameter (name + its decoded value list)."""
    rendered = []
    for value in values:
        encoded = rfc6868_encode(value)
        # Values containing structural delimiters are emitted as quoted
        # strings.  The test is on the decoded value; RFC 6868 encoding
        # leaves ',' ';' ':' untouched.
        if any(ch in value for ch in (",", ";", ":")):
            encoded = '"' + encoded + '"'
        rendered.append(encoded)
    return name + "=" + ",".join(rendered)


def _serialize_value(name, value):
    """Serialize a decoded property value back to vCard text."""
    if name in STRUCTURED_SEGMENTS:
        segments = []
        for segment in value:
            segments.append(",".join(escape_text(item) for item in segment))
        return ";".join(segments)

    if name in LIST_PROPERTIES:
        return ",".join(escape_text(item) for item in value)

    return escape_text(value)


def _serialize_property(prop):
    """Serialize one normalized property dict to a logical content line."""
    head = [prop["name"]]
    for param_name in sorted(prop["params"].keys()):
        head.append(_serialize_parameter(param_name, prop["params"][param_name]))
    line = ";".join(head) + ":" + _serialize_value(prop["name"], prop["value"])
    if prop["group"]:
        line = prop["group"].lower() + "." + line
    return line


def fold_content_line(line):
    """Fold one logical content line into physical lines.

    Every returned physical line is at most 75 UTF-8 bytes.  Continuation
    lines start with a single space and never split a multi-byte UTF-8
    sequence.
    """
    data = line.encode("utf-8")
    if len(data) <= MAX_LINE_BYTES:
        return [line]

    physical = []
    pos = 0
    first_chunk = True
    total = len(data)

    while pos < total:
        limit = MAX_LINE_BYTES if first_chunk else CONTINUATION_PAYLOAD_BYTES
        end = min(pos + limit, total)

        # Step back to a character boundary if the cut landed inside a
        # multi-byte sequence (a UTF-8 continuation byte starts with 10).
        while end < total and end > pos and (data[end] & 0xC0) == 0x80:
            end -= 1
        if end == pos:  # defensive: cannot happen with the limits used
            end = min(pos + 1, total)

        chunk = data[pos:end].decode("utf-8")
        if first_chunk:
            physical.append(chunk)
            first_chunk = False
        else:
            physical.append(" " + chunk)
        pos = end

    return physical


def _sort_key(index, prop):
    pref_rank = prop["pref"] if prop["pref"] is not None else DEFAULT_PREF_RANK
    return (prop["name"], pref_rank, prop["group"] or "", index)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def parse_vcards(text):
    """Parse vCard 4.0 text.

    Returns ``{"op": "parse", "ok": bool, "error_code": str|None,
    "cards": [...]}``.  Validation/lexing failures yield ``ok=False`` with
    one of ``UNSUPPORTED_VERSION``, ``MISSING_FN``, ``INVALID_PREF`` or a
    structural error code.
    """
    result = {"op": "parse", "ok": True, "error_code": None, "cards": []}
    try:
        result["cards"] = _parse_all(text)
    except VCardError as exc:
        return {"op": "parse", "ok": False, "error_code": exc.code, "cards": []}
    except Exception:  # pragma: no cover - defensive boundary
        return {"op": "parse", "ok": False, "error_code": "INVALID_VCARD", "cards": []}
    return result


def canonicalize_vcards(text):
    """Validate then emit normalized, sorted and safely folded vCard text."""
    parsed = parse_vcards(text)
    if not parsed["ok"]:
        return {
            "op": "canonicalize",
            "ok": False,
            "error_code": parsed["error_code"],
            "text": None,
            "card_count": 0,
        }

    physical_lines = []
    for card in parsed["cards"]:
        physical_lines.extend(fold_content_line("BEGIN:VCARD"))
        physical_lines.extend(fold_content_line("VERSION:" + VERSION))

        ordered = sorted(
            enumerate(card["properties"]),
            key=lambda item: _sort_key(item[0], item[1]),
        )
        for _, prop in ordered:
            physical_lines.extend(fold_content_line(_serialize_property(prop)))

        physical_lines.extend(fold_content_line("END:VCARD"))

    text_out = "\r\n".join(physical_lines) + "\r\n"
    return {
        "op": "canonicalize",
        "ok": True,
        "error_code": None,
        "text": text_out,
        "card_count": len(parsed["cards"]),
    }


def run_operations(operations):
    """Execute the checker operation list and return one result per op."""
    results = []
    for item in operations:
        op = item["op"]
        if op == "parse":
            results.append(parse_vcards(item["text"]))
        elif op == "canonicalize":
            results.append(canonicalize_vcards(item["text"]))
        else:
            raise ValueError(f"unsupported op: {op!r}")
    return results
