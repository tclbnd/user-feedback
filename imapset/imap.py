"""IMAP sequence-set and SEARCH evaluator (RFC 3501).

Implements:
- RFC 3501 section 9 sequence-set parsing/expansion (incl. ``*`` and
  reversed ranges such as ``5:3`` / ``*:5``).
- RFC 3501 section 6.4.4 SEARCH compound query parsing and evaluation
  (implicit AND, prefix ``NOT``, prefix binary ``OR``, parenthesised
  groups, quoted strings, ``{n}`` literals, ``DD-Mon-YYYY`` dates).
- Strict message schema validation per the repository README.
"""
from __future__ import annotations

import re
from datetime import date


class ImapSetError(ValueError):
    """Raised on invalid IMAP sequence-set, SEARCH syntax, or message schema."""


# ---------------------------------------------------------------------------
# message schema
# ---------------------------------------------------------------------------

_UID_MAX = 4294967295
_ISO_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


def _check_uid_mode(uid_mode):
    if type(uid_mode) is not bool:
        raise ImapSetError("uid_mode must be a strict bool")


def _validate_messages(messages):
    if not isinstance(messages, list):
        raise ImapSetError("messages must be a list")
    norm = []
    prev_uid = 0
    for pos, m in enumerate(messages, 1):
        if not isinstance(m, dict):
            raise ImapSetError(f"message #{pos} must be an object")
        uid = m.get("uid")
        if type(uid) is not int or not 1 <= uid <= _UID_MAX:
            raise ImapSetError(
                f"message #{pos}: uid must be an integer in 1..{_UID_MAX}"
            )
        if uid <= prev_uid:
            raise ImapSetError(f"message #{pos}: uid values must be strictly increasing")
        prev_uid = uid
        size = m.get("size")
        if type(size) is not int or size < 0:
            raise ImapSetError(f"message #{pos}: size must be a non-negative integer")
        raw_date = m.get("internal_date")
        if not isinstance(raw_date, str) or not _ISO_DATE_RE.fullmatch(raw_date):
            raise ImapSetError(
                f"message #{pos}: internal_date must match YYYY-MM-DD"
            )
        try:
            internal = date.fromisoformat(raw_date)
        except ValueError:
            raise ImapSetError(
                f"message #{pos}: invalid internal_date {raw_date!r}"
            ) from None
        flags = m.get("flags", [])
        if not isinstance(flags, list) or any(not isinstance(f, str) for f in flags):
            raise ImapSetError(f"message #{pos}: flags must be a list of strings")
        headers = m.get("headers", {})
        if not isinstance(headers, dict):
            raise ImapSetError(f"message #{pos}: headers must be an object")
        norm_headers = {}
        for hname, hval in headers.items():
            if not isinstance(hname, str):
                raise ImapSetError(f"message #{pos}: header names must be strings")
            if isinstance(hval, str):
                values = [hval]
            elif isinstance(hval, list) and all(isinstance(v, str) for v in hval):
                values = list(hval)
            else:
                raise ImapSetError(
                    f"message #{pos}: header {hname!r} must be a string or list of strings"
                )
            norm_headers.setdefault(hname.casefold(), []).extend(values)
        body = m.get("body", "")
        if not isinstance(body, str):
            raise ImapSetError(f"message #{pos}: body must be a string")
        norm.append(
            {
                "uid": uid,
                "size": size,
                "date": internal,
                "flags": {f.casefold() for f in flags},
                "headers": norm_headers,
                "body": body,
            }
        )
    return norm


# ---------------------------------------------------------------------------
# sequence-set (RFC 3501 section 9)
# ---------------------------------------------------------------------------

_NZ_NUMBER_RE = re.compile(r"[1-9][0-9]*\Z")


def _parse_seq_number(text):
    if text == "*":
        return "*"
    if not _NZ_NUMBER_RE.fullmatch(text):
        raise ImapSetError(f"invalid seq-number: {text!r}")
    return int(text)


def parse_sequence_set(expr):
    """Parse a sequence-set into a list of ``[lo, hi]`` segments.

    Each bound is an ``int`` or the string ``"*"``.  A single value ``n``
    yields ``[n, n]``; ranges with two integer bounds are normalised to
    ascending order.
    """
    if not isinstance(expr, str):
        raise ImapSetError("sequence_set must be a string")
    if not expr:
        raise ImapSetError("empty sequence_set")
    ranges = []
    for part in expr.split(","):
        if not part:
            raise ImapSetError("empty element in sequence_set")
        if ":" in part:
            pieces = part.split(":")
            if len(pieces) != 2:
                raise ImapSetError(f"invalid seq-range: {part!r}")
            lo = _parse_seq_number(pieces[0])
            hi = _parse_seq_number(pieces[1])
            if lo != "*" and hi != "*" and lo > hi:
                lo, hi = hi, lo
            ranges.append([lo, hi])
        else:
            value = _parse_seq_number(part)
            ranges.append([value, value])
    return ranges


def _in_ranges(ranges, value, star):
    for lo, hi in ranges:
        a = star if lo == "*" else lo
        b = star if hi == "*" else hi
        if a > b:
            a, b = b, a
        if a <= value <= b:
            return True
    return False


def expand_sequence_set(expr, messages, uid_mode=False):
    """Expand a sequence-set against ``messages``.

    Returns the sorted, de-duplicated list of matching sequence numbers
    (``uid_mode=False``) or UIDs (``uid_mode=True``).  ``*`` denotes the
    largest message number in the mailbox (message count, or largest UID
    in UID mode).
    """
    _check_uid_mode(uid_mode)
    msgs = _validate_messages(messages)
    ranges = parse_sequence_set(expr)
    if not msgs:
        return []
    star = msgs[-1]["uid"] if uid_mode else len(msgs)
    hits = set()
    for idx, m in enumerate(msgs, 1):
        value = m["uid"] if uid_mode else idx
        if _in_ranges(ranges, value, star):
            hits.add(value)
    return sorted(hits)


# ---------------------------------------------------------------------------
# SEARCH lexer (RFC 3501 section 9: quoted strings, {n} literals, atoms)
# ---------------------------------------------------------------------------

_ATOM_STOP = set('(){}" \t\r\n')


def _read_quoted(query, i):
    # query[i] == '"'
    buf = []
    i += 1
    n = len(query)
    while i < n:
        c = query[i]
        if c == '"':
            return "".join(buf), i + 1
        if c == "\\":
            i += 1
            if i >= n or query[i] not in ('"', "\\"):
                raise ImapSetError("invalid quoted-pair in quoted string")
            buf.append(query[i])
            i += 1
        elif c in "\r\n" or ord(c) < 0x20 or ord(c) == 0x7F:
            raise ImapSetError("control character in quoted string")
        else:
            buf.append(c)
            i += 1
    raise ImapSetError("unterminated quoted string")


def _read_literal(query, i):
    # query[i] == '{'
    n = len(query)
    j = query.find("}", i + 1)
    if j == -1:
        raise ImapSetError("unterminated literal length")
    num = query[i + 1 : j]
    if not num or not num.isascii() or not num.isdigit():
        raise ImapSetError(f"invalid literal length: {num!r}")
    count = int(num)
    if query[j + 1 : j + 3] != "\r\n":
        raise ImapSetError("literal length must be followed by CRLF")
    k = j + 3
    buf = []
    total = 0
    while total < count:
        if k >= n:
            raise ImapSetError("literal body shorter than declared length")
        ch = query[k]
        try:
            width = len(ch.encode("utf-8"))
        except UnicodeEncodeError:
            raise ImapSetError("literal is not valid UTF-8") from None
        if total + width > count:
            raise ImapSetError("literal length splits a UTF-8 character")
        buf.append(ch)
        total += width
        k += 1
    return "".join(buf), k


def _tokenize(query):
    tokens = []
    i, n = 0, len(query)
    while i < n:
        c = query[i]
        if c in " \t\r\n":
            i += 1
        elif c == "(":
            tokens.append(("lpar", "("))
            i += 1
        elif c == ")":
            tokens.append(("rpar", ")"))
            i += 1
        elif c == '"':
            value, i = _read_quoted(query, i)
            tokens.append(("quoted", value))
        elif c == "{":
            value, i = _read_literal(query, i)
            tokens.append(("literal", value))
        elif ord(c) < 0x20 or ord(c) == 0x7F:
            raise ImapSetError("control character in search query")
        else:
            j = i
            while j < n:
                cj = query[j]
                if cj in _ATOM_STOP or ord(cj) < 0x20 or ord(cj) == 0x7F:
                    break
                j += 1
            tokens.append(("atom", query[i:j]))
            i = j
    tokens.append(("eof", None))
    return tokens


# ---------------------------------------------------------------------------
# SEARCH parser (RFC 3501 section 6.4.4)
# ---------------------------------------------------------------------------

_NULLARY_KEYS = {
    "ALL",
    "SEEN", "UNSEEN",
    "FLAGGED", "UNFLAGGED",
    "ANSWERED", "UNANSWERED",
    "DELETED", "UNDELETED",
    "DRAFT", "UNDRAFT",
}
_FLAG_KEYS = {"KEYWORD", "UNKEYWORD"}
_NUMBER_KEYS = {"LARGER", "SMALLER"}
_DATE_KEYS = {"ON", "BEFORE", "SINCE"}
_STRING_KEYS = {"FROM", "TO", "SUBJECT", "BODY", "TEXT"}

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_SEARCH_DATE_RE = re.compile(r"([0-9]{1,2})-([A-Za-z]{3})-([0-9]{4})\Z")
_NUMBER_RE = re.compile(r"[0-9]+\Z")


def _parse_search_date(text):
    m = _SEARCH_DATE_RE.fullmatch(text)
    if not m:
        raise ImapSetError(f"invalid date: {text!r}")
    day_s, mon_s, year_s = m.groups()
    month = _MONTHS.get(mon_s.lower())
    if month is None:
        raise ImapSetError(f"invalid date month: {text!r}")
    try:
        parsed = date(int(year_s), month, int(day_s))
    except ValueError:
        raise ImapSetError(f"invalid date: {text!r}") from None
    return parsed.isoformat()


class _SearchParser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    def _peek(self):
        return self.tokens[self.pos]

    def _advance(self):
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def parse(self):
        node = self._parse_key_list()
        kind, _ = self._peek()
        if kind != "eof":
            raise ImapSetError("unexpected ')' in search query")
        return node

    def _parse_key_list(self):
        keys = []
        while self._peek()[0] not in ("rpar", "eof"):
            keys.append(self._parse_key())
        if not keys:
            raise ImapSetError("empty search key list")
        if len(keys) == 1:
            return keys[0]
        return {"type": "and", "keys": keys}

    def _expect_astring(self, what):
        kind, value = self._advance()
        if kind not in ("atom", "quoted", "literal"):
            raise ImapSetError(f"expected {what}")
        return value

    def _expect_string(self, word):
        kind, value = self._advance()
        if kind not in ("quoted", "literal"):
            raise ImapSetError(f"{word} expects a quoted string or literal")
        return value

    def _parse_key(self):
        kind, value = self._advance()
        if kind == "lpar":
            node = self._parse_key_list()
            if self._peek()[0] != "rpar":
                raise ImapSetError("unbalanced '(' in search query")
            self._advance()
            return node
        if kind != "atom":
            raise ImapSetError("expected a search key")
        word = value.upper()
        if word == "NOT":
            return {"type": "not", "key": self._parse_key()}
        if word == "OR":
            return {"type": "or", "a": self._parse_key(), "b": self._parse_key()}
        if word in _NULLARY_KEYS:
            return {"type": "key", "name": word}
        if word in _FLAG_KEYS:
            return {"type": "key", "name": word, "flag": self._expect_astring("flag")}
        if word in _NUMBER_KEYS:
            tok_kind, tok_val = self._advance()
            if tok_kind != "atom" or not _NUMBER_RE.fullmatch(tok_val):
                raise ImapSetError(f"{word} expects a non-negative number")
            return {"type": "key", "name": word, "number": int(tok_val)}
        if word in _DATE_KEYS:
            tok_kind, tok_val = self._advance()
            if tok_kind not in ("atom", "quoted"):
                raise ImapSetError(f"{word} expects a date (DD-Mon-YYYY)")
            return {"type": "key", "name": word, "date": _parse_search_date(tok_val)}
        if word in _STRING_KEYS:
            return {"type": "key", "name": word, "text": self._expect_string(word)}
        if word == "HEADER":
            field = self._expect_astring("header field name")
            text = self._expect_string("HEADER")
            return {"type": "key", "name": "HEADER", "field": field, "text": text}
        if word == "UID":
            tok_kind, tok_val = self._advance()
            if tok_kind != "atom":
                raise ImapSetError("UID expects a sequence-set")
            return {"type": "uid_set", "ranges": parse_sequence_set(tok_val)}
        try:
            ranges = parse_sequence_set(value)
        except ImapSetError:
            raise ImapSetError(f"unknown search key: {value!r}") from None
        return {"type": "seq_set", "ranges": ranges}


def parse_search_query(query):
    """Parse a SEARCH query string into an AST (nested dict)."""
    if not isinstance(query, str) or not query.strip():
        raise ImapSetError("search query must be a non-empty string")
    return _SearchParser(_tokenize(query)).parse()


# ---------------------------------------------------------------------------
# SEARCH evaluation
# ---------------------------------------------------------------------------

_SYSTEM_FLAGS = {
    "SEEN": (True, "\\seen"),
    "UNSEEN": (False, "\\seen"),
    "FLAGGED": (True, "\\flagged"),
    "UNFLAGGED": (False, "\\flagged"),
    "ANSWERED": (True, "\\answered"),
    "UNANSWERED": (False, "\\answered"),
    "DELETED": (True, "\\deleted"),
    "UNDELETED": (False, "\\deleted"),
    "DRAFT": (True, "\\draft"),
    "UNDRAFT": (False, "\\draft"),
}

_HEADER_FOR_KEY = {"FROM": "from", "TO": "to", "SUBJECT": "subject"}


def _eval_node(node, msg, seq, count, max_uid):
    ntype = node["type"]
    if ntype == "and":
        return all(_eval_node(k, msg, seq, count, max_uid) for k in node["keys"])
    if ntype == "or":
        return _eval_node(node["a"], msg, seq, count, max_uid) or _eval_node(
            node["b"], msg, seq, count, max_uid
        )
    if ntype == "not":
        return not _eval_node(node["key"], msg, seq, count, max_uid)
    if ntype == "seq_set":
        return _in_ranges(node["ranges"], seq, count)
    if ntype == "uid_set":
        return _in_ranges(node["ranges"], msg["uid"], max_uid)

    name = node["name"]
    if name == "ALL":
        return True
    if name in _SYSTEM_FLAGS:
        want, flag = _SYSTEM_FLAGS[name]
        return (flag in msg["flags"]) == want
    if name in _FLAG_KEYS:
        present = node["flag"].casefold() in msg["flags"]
        return present if name == "KEYWORD" else not present
    if name == "LARGER":
        return msg["size"] > node["number"]
    if name == "SMALLER":
        return msg["size"] < node["number"]
    if name in _DATE_KEYS:
        bound = date.fromisoformat(node["date"])
        if name == "ON":
            return msg["date"] == bound
        if name == "BEFORE":
            return msg["date"] < bound
        return msg["date"] >= bound
    if name in _HEADER_FOR_KEY:
        needle = node["text"].casefold()
        values = msg["headers"].get(_HEADER_FOR_KEY[name], [])
        return any(needle in v.casefold() for v in values)
    if name == "HEADER":
        values = msg["headers"].get(node["field"].casefold())
        if values is None:
            return False
        needle = node["text"].casefold()
        if not needle:
            return True
        return any(needle in v.casefold() for v in values)
    if name == "BODY":
        return node["text"].casefold() in msg["body"].casefold()
    if name == "TEXT":
        needle = node["text"].casefold()
        if needle in msg["body"].casefold():
            return True
        return any(
            needle in v.casefold()
            for values in msg["headers"].values()
            for v in values
        )
    raise ImapSetError(f"unsupported search key: {name!r}")


def evaluate_search(query, messages, uid_mode=False):
    """Evaluate a SEARCH query (string or AST from :func:`parse_search_query`).

    Returns the sorted list of matching sequence numbers, or UIDs when
    ``uid_mode`` is true.
    """
    _check_uid_mode(uid_mode)
    msgs = _validate_messages(messages)
    if isinstance(query, str):
        ast = parse_search_query(query)
    elif isinstance(query, dict):
        ast = query
    else:
        raise ImapSetError("query must be a string or a parsed search AST")
    count = len(msgs)
    max_uid = msgs[-1]["uid"] if msgs else 0
    out = []
    for idx, m in enumerate(msgs, 1):
        if _eval_node(ast, m, idx, count, max_uid):
            out.append(m["uid"] if uid_mode else idx)
    return out


# ---------------------------------------------------------------------------
# case driver
# ---------------------------------------------------------------------------

def evaluate_case(payload):
    """Validate a top-level case payload and run all of its operations."""
    if not isinstance(payload, dict):
        raise ImapSetError("case payload must be an object")
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ImapSetError("case name must be a non-empty string")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise ImapSetError("operations must be a non-empty list")
    results = []
    for item in ops:
        if not isinstance(item, dict):
            raise ImapSetError("each operation must be an object")
        op = item.get("op")
        if op == "parse_set":
            results.append(
                {"op": "parse_set", "ranges": parse_sequence_set(item.get("sequence_set"))}
            )
        elif op == "expand":
            results.append(
                {
                    "op": "expand",
                    "matched": expand_sequence_set(
                        item.get("sequence_set"),
                        item.get("messages"),
                        item.get("uid_mode", False),
                    ),
                }
            )
        elif op == "search":
            results.append(
                {
                    "op": "search",
                    "matched": evaluate_search(
                        item.get("query"),
                        item.get("messages"),
                        item.get("uid_mode", False),
                    ),
                }
            )
        else:
            raise ImapSetError(f"unsupported op: {op!r}")
    return {"name": name, "valid": True, "results": results, "error": None}
