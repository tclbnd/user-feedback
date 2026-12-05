"""DNS master-file parser and zone consistency auditor (RFC 1034/1035/2181/4592/7505).

The public API is :func:`parse_zone`, :func:`audit_zone` and
:func:`run_operations`, re-exported from :mod:`zonecheck`.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

MAX_TTL = 2147483647
MAX_NAME_WIRE = 255
MAX_LABEL_BYTES = 63
MAX_CHAR_STRING = 255

CLASSES = {"IN": "IN", "CH": "CH", "HS": "HS"}
DNSSEC_META_TYPES = {"RRSIG", "NSEC", "NSEC3"}


class ZoneParseError(Exception):
    """Internal signal for a malformed master file."""

    def __init__(self, code: str = "SYNTAX_ERROR", message: str = "", line: Optional[int] = None):
        super().__init__(message or code)
        self.code = code
        self.message = message
        self.line = line


@dataclass
class LogicalRecord:
    """One logical master-file record with parentheses already collapsed."""

    lineno: int
    owner_omitted: bool
    tokens: List[str]


# ---------------------------------------------------------------------------
# Tokenizer: quote-aware comments, parenthesis grouping, owner-indent flag
# ---------------------------------------------------------------------------

def tokenize_zone(text: str) -> List[LogicalRecord]:
    """Split master-file text into logical records.

    * ``;`` starts a comment only outside double-quoted strings and runs to
      end of line (RFC 1035 §5.1), so semicolons inside ``"..."`` are literal.
    * ``(`` / ``)`` group tokens across physical lines; newlines inside a
      group are whitespace.
    * Quoted strings (backslash escapes honoured) remain one token.
    * ``owner_omitted`` marks a record whose first physical line begins with
      whitespace (empty owner field -> inherit the previous owner).
    """

    records: List[LogicalRecord] = []
    n = len(text)
    i = 0
    line = 1
    col = 0
    depth = 0

    rec_tokens: List[str] = []
    cur_tok: List[str] = []
    rec_start_line: Optional[int] = None
    rec_first_col: Optional[int] = None

    def flush_token() -> None:
        if cur_tok:
            rec_tokens.append("".join(cur_tok))
            cur_tok.clear()

    def emit_record(end_line: int) -> None:
        nonlocal rec_tokens, cur_tok, rec_start_line, rec_first_col
        flush_token()
        if rec_tokens:
            assert rec_start_line is not None
            owner_omitted = rec_first_col is not None and rec_first_col > 0
            records.append(LogicalRecord(
                lineno=rec_start_line,
                owner_omitted=owner_omitted,
                tokens=list(rec_tokens),
            ))
        rec_tokens = []
        cur_tok = []
        rec_start_line = None
        rec_first_col = None

    while i < n:
        c = text[i]

        if c == "\n":
            line += 1
            col = 0
            flush_token()
            if depth == 0:
                emit_record(line - 1)
            i += 1
            continue

        if c in " \t\r":
            col += 1
            flush_token()
            i += 1
            continue

        if c == ";":
            flush_token()
            while i < n and text[i] != "\n":
                i += 1
            continue

        if c == "(":
            if rec_start_line is None:
                rec_start_line = line
                rec_first_col = col
            flush_token()
            rec_tokens.append("(")
            depth += 1
            col += 1
            i += 1
            continue

        if c == ")":
            flush_token()
            depth -= 1
            if depth < 0:
                raise ZoneParseError("SYNTAX_ERROR", "unexpected ')' without matching '('", line)
            rec_tokens.append(")")
            col += 1
            i += 1
            continue

        if c == '"':
            if rec_start_line is None:
                rec_start_line = line
                rec_first_col = col
            if cur_tok:
                flush_token()
            qline = line
            buf = ['"']
            j = i + 1
            closed = False
            while j < n:
                cc = text[j]
                if cc == "\\" and j + 1 < n:
                    buf.append(cc)
                    buf.append(text[j + 1])
                    if text[j + 1] == "\n":
                        line += 1
                    j += 2
                    continue
                if cc == '"':
                    buf.append('"')
                    closed = True
                    j += 1
                    break
                if cc == "\n":
                    line += 1
                    col = 0
                else:
                    col += 1
                buf.append(cc)
                j += 1
            if not closed:
                raise ZoneParseError("SYNTAX_ERROR", "unterminated quoted string", qline)
            rec_tokens.append("".join(buf))
            i = j
            continue

        if rec_start_line is None:
            rec_start_line = line
            rec_first_col = col
        cur_tok.append(c)
        col += 1
        i += 1

    flush_token()
    if depth != 0:
        raise ZoneParseError("SYNTAX_ERROR", "unclosed '(' grouping", line)
    if rec_tokens:
        emit_record(line)

    return records


# ---------------------------------------------------------------------------
# TTL / duration (RFC 1035 / README: digits or w/d/h/m/s combinations)
# ---------------------------------------------------------------------------

_DURATION_PART = re.compile(r"^(\d+)([wdhms])$")
_DURATION_FULL = re.compile(r"^(?:\d+[wdhms])+$")
_PURE_DIGITS = re.compile(r"^\d+$")
_UNIT_SECONDS = {"w": 7 * 24 * 3600, "d": 24 * 3600, "h": 3600, "m": 60, "s": 1}


def parse_duration_value(token: str, max_value: int = MAX_TTL) -> int:
    """Parse a time token: non-negative integer seconds or ``1d12h`` combo.

    Used for TTLs (README cap ``MAX_TTL``) and for SOA timer fields, which
    the strict fixture expresses with the same ``w/d/h/m/s`` suffixes
    (RFC 1035 SOA timers are seconds on the wire).
    """
    if _PURE_DIGITS.match(token):
        value = int(token)
    elif _DURATION_FULL.match(token):
        value = 0
        for part in re.findall(r"\d+[wdhms]", token):
            m = _DURATION_PART.match(part)
            if not m:  # pragma: no cover - guarded by the full match
                raise ZoneParseError("SYNTAX_ERROR", f"invalid duration: {token!r}")
            value += int(m.group(1)) * _UNIT_SECONDS[m.group(2)]
    else:
        raise ZoneParseError("SYNTAX_ERROR", f"invalid time value: {token!r}")
    if value < 0 or value > max_value:
        raise ZoneParseError("SYNTAX_ERROR", f"time value out of range [0, {max_value}]: {token!r}")
    return value


def parse_ttl_value(token: str) -> int:
    """Parse a TTL token with the README-mandated 2147483647 ceiling."""
    return parse_duration_value(token, MAX_TTL)


def is_ttl_token(token: str) -> bool:
    return bool(_PURE_DIGITS.match(token) or _DURATION_FULL.match(token))


def looks_like_ttl_token(token: str) -> bool:
    """A malformed token that was plainly intended as a TTL (starts with digit)."""
    return bool(token[:1].isdigit()) and not is_ttl_token(token)


# ---------------------------------------------------------------------------
# Domain names: escapes, canonical lower FQDN, length validation
# ---------------------------------------------------------------------------

def _scan_presentation(pres: str) -> List[Tuple[str, bytes]]:
    """Split a presentation FQDN into ``(decoded_label_str, label_wire_bytes)``.

    Unescaped dots separate labels; ``\\X`` and ``\\DDD`` escapes are resolved
    so an escaped dot stays inside its label.
    """

    labels: List[Tuple[str, bytes]] = []
    cur_str: List[str] = []
    cur_wire = bytearray()
    i = 0
    n = len(pres)

    def finish_label() -> None:
        labels.append(("".join(cur_str), bytes(cur_wire)))
        cur_str.clear()
        cur_wire.clear()

    while i < n:
        c = pres[i]
        if c == ".":
            finish_label()
            i += 1
            continue
        if c == "\\":
            if i + 3 < n and pres[i + 1].isdigit() and pres[i + 2].isdigit() and pres[i + 3].isdigit():
                value = int(pres[i + 1:i + 4])
                if value > 255:
                    raise ZoneParseError("SYNTAX_ERROR", f"escaped byte out of range: {pres[i:i+4]!r}")
                cur_str.append(chr(value))
                cur_wire.append(value)
                i += 4
                continue
            if i + 1 < n:
                x = pres[i + 1]
                cur_str.append(x)
                try:
                    cur_wire.extend(x.encode("ascii"))
                except UnicodeEncodeError:
                    cur_wire.extend(x.encode("utf-8"))
                i += 2
                continue
            raise ZoneParseError("SYNTAX_ERROR", "trailing backslash in domain name")
        if c in " \t\r\n" or ord(c) < 0x20 or ord(c) == 0x7F:
            raise ZoneParseError("SYNTAX_ERROR", "illegal whitespace/control character in domain name")
        cur_str.append(c)
        cur_wire.extend(c.encode("utf-8"))
        i += 1
    if cur_str or cur_wire:
        finish_label()
    return labels


def canonicalize_name(presentation_fqdn: str) -> str:
    """Validate and lowercase an absolute presentation domain name (ends with '.')."""
    labels = _scan_presentation(presentation_fqdn)

    if len(labels) == 1 and labels[0][0] == "" and labels[0][1] == b"":
        return "."

    for _s, wire in labels:
        if not 1 <= len(wire) <= MAX_LABEL_BYTES:
            raise ZoneParseError(
                "SYNTAX_ERROR",
                f"label length must be 1..{MAX_LABEL_BYTES} bytes, got {len(wire)}",
            )
    wire_len = sum(len(w) + 1 for _s, w in labels) + 1  # length octets + root zero
    if wire_len > MAX_NAME_WIRE:
        raise ZoneParseError("SYNTAX_ERROR", f"domain encoding exceeds {MAX_NAME_WIRE} bytes")

    return ".".join(s.lower() for s, _w in labels) + "."


def normalize_name(raw: str, cur_origin: str) -> str:
    """Normalize a presentation name against the current ``$ORIGIN``."""
    if raw == "@":
        return cur_origin
    if not raw:
        raise ZoneParseError("SYNTAX_ERROR", "empty domain name")
    trailing_dot = raw.endswith(".") and not (len(raw) >= 2 and raw[-2] == "\\")
    if trailing_dot:
        return canonicalize_name(raw)
    return canonicalize_name(raw + "." + cur_origin)


def normalize_origin(origin: Any) -> str:
    """Normalize and validate the operation's initial origin."""
    if not isinstance(origin, str) or not origin.strip():
        raise ZoneParseError("SYNTAX_ERROR", "origin must be a non-empty string")
    o = origin.strip()
    if not o.endswith("."):
        o = o + "."
    return canonicalize_name(o)


def name_labels(owner_fqdn: str) -> List[str]:
    """Labels of a canonical FQDN (root ``.`` -> ``[]``)."""
    if owner_fqdn == ".":
        return []
    return owner_fqdn[:-1].split(".")


def is_in_zone(owner_fqdn: str, apex: str) -> bool:
    """Label-boundary-aware subdomain test (replaces the naive endswith trap)."""
    if apex == ".":
        return True
    if owner_fqdn == apex:
        return True
    return owner_fqdn.endswith("." + apex)


def has_illegal_wildcard(owner_fqdn: str) -> bool:
    """True unless every ``*`` is the sole character of the leftmost label."""
    for idx, label in enumerate(name_labels(owner_fqdn)):
        if "*" in label and not (idx == 0 and label == "*"):
            return True
    return False


# ---------------------------------------------------------------------------
# TXT character strings
# ---------------------------------------------------------------------------

def decode_character_string(token: str) -> Tuple[str, bytes]:
    """Decode a TXT character-string token; return text and wire octets."""
    if len(token) >= 2 and token[0] == '"' and token[-1] == '"':
        body = token[1:-1]
    else:
        body = token
    chars: List[str] = []
    wire = bytearray()
    i = 0
    n = len(body)
    while i < n:
        c = body[i]
        if c == "\\" and i + 1 < n:
            if i + 3 <= n and body[i + 1].isdigit() and body[i + 2].isdigit() and body[i + 3].isdigit():
                value = int(body[i + 1:i + 4])
                if value > 255:
                    raise ZoneParseError("SYNTAX_ERROR", "escaped byte out of range in TXT")
                chars.append(chr(value))
                wire.append(value)
                i += 4
                continue
            x = body[i + 1]
            chars.append(x)
            wire.extend(x.encode("utf-8"))
            i += 2
            continue
        chars.append(c)
        wire.extend(c.encode("utf-8"))
        i += 1
    return "".join(chars), bytes(wire)


def _strict_int(token: str, what: str, minimum: int = 0, maximum: int = 0xFFFFFFFF) -> int:
    if not _PURE_DIGITS.match(token):
        raise ZoneParseError("SYNTAX_ERROR", f"{what} must be an integer, got {token!r}")
    value = int(token)
    if not minimum <= value <= maximum:
        raise ZoneParseError("SYNTAX_ERROR", f"{what}={value} out of range [{minimum},{maximum}]")
    return value


def _parse_timer(token: str, what: str) -> int:
    """SOA refresh/retry/expire/minimum: integer seconds or duration suffix."""
    try:
        return parse_duration_value(token, 0xFFFFFFFF)
    except ZoneParseError:
        raise ZoneParseError(
            "SYNTAX_ERROR",
            f"{what} must be integer seconds or a w/d/h/m/s duration, got {token!r}",
        )


# ---------------------------------------------------------------------------
# Record header + rdata
# ---------------------------------------------------------------------------

def _parse_header(tokens: List[str]) -> Tuple[Optional[int], str, str, int]:
    """Parse fields after the owner: ``[ttl] [class] type`` or reverse order."""
    p = 0
    ttl: Optional[int] = None
    rclass = "IN"
    saw_class = False

    while p < len(tokens):
        tok = tokens[p]
        up = tok.upper()
        if not saw_class and up in CLASSES:
            rclass = CLASSES[up]
            saw_class = True
            p += 1
            continue
        if ttl is None and is_ttl_token(tok):
            ttl = parse_ttl_value(tok)
            p += 1
            continue
        if looks_like_ttl_token(tok):
            raise ZoneParseError("SYNTAX_ERROR", f"invalid TTL specification: {tok!r}")
        break

    if p >= len(tokens):
        raise ZoneParseError("SYNTAX_ERROR", "missing record type")

    rtype = tokens[p].upper()
    p += 1
    return ttl, rclass, rtype, p


def _parse_rdata(rtype: str, rest: List[str], cur_origin: str) -> Dict[str, Any]:
    if rtype == "A":
        if len(rest) != 1:
            raise ZoneParseError("SYNTAX_ERROR", "A record requires exactly one address")
        try:
            addr = ipaddress.IPv4Address(rest[0])
        except (ipaddress.AddressValueError, ValueError):
            raise ZoneParseError("SYNTAX_ERROR", f"invalid IPv4 address: {rest[0]!r}")
        return {"address": str(addr)}

    if rtype == "AAAA":
        if len(rest) != 1:
            raise ZoneParseError("SYNTAX_ERROR", "AAAA record requires exactly one address")
        try:
            addr = ipaddress.IPv6Address(rest[0])
        except (ipaddress.AddressValueError, ValueError):
            raise ZoneParseError("SYNTAX_ERROR", f"invalid IPv6 address: {rest[0]!r}")
        return {"address": str(addr)}

    if rtype in ("NS", "CNAME", "PTR"):
        if len(rest) != 1:
            raise ZoneParseError("SYNTAX_ERROR", f"{rtype} record requires exactly one target")
        return {"target": normalize_name(rest[0], cur_origin)}

    if rtype == "MX":
        if len(rest) != 2:
            raise ZoneParseError("SYNTAX_ERROR", "MX record requires preference and exchange")
        pref = _strict_int(rest[0], "MX preference", 0, 65535)
        return {"preference": pref, "exchange": normalize_name(rest[1], cur_origin)}

    if rtype == "SRV":
        if len(rest) != 4:
            raise ZoneParseError("SYNTAX_ERROR", "SRV record requires priority weight port target")
        return {
            "priority": _strict_int(rest[0], "SRV priority", 0, 65535),
            "weight": _strict_int(rest[1], "SRV weight", 0, 65535),
            "port": _strict_int(rest[2], "SRV port", 0, 65535),
            "target": normalize_name(rest[3], cur_origin),
        }

    if rtype == "SOA":
        if len(rest) != 7:
            raise ZoneParseError("SYNTAX_ERROR", f"SOA record requires 7 rdata fields, got {len(rest)}")
        return {
            "mname": normalize_name(rest[0], cur_origin),
            "rname": normalize_name(rest[1], cur_origin),
            "serial": _strict_int(rest[2], "SOA serial", 0, 0xFFFFFFFF),
            "refresh": _parse_timer(rest[3], "SOA refresh"),
            "retry": _parse_timer(rest[4], "SOA retry"),
            "expire": _parse_timer(rest[5], "SOA expire"),
            "minimum": _parse_timer(rest[6], "SOA minimum"),
        }

    if rtype == "TXT":
        if not rest:
            raise ZoneParseError("SYNTAX_ERROR", "TXT record requires at least one character-string")
        strings: List[str] = []
        for seg in rest:
            text, wire = decode_character_string(seg)
            if len(wire) > MAX_CHAR_STRING:
                raise ZoneParseError("SYNTAX_ERROR", f"TXT segment exceeds {MAX_CHAR_STRING} bytes ({len(wire)})")
            strings.append(text)
        return {"strings": strings, "text": "".join(strings)}

    # RRSIG / NSEC / NSEC3 and any other type: preserve the raw presentation.
    return {"raw": " ".join(rest)}


def _parse_failure(apex: str, exc: ZoneParseError) -> Dict[str, Any]:
    return {
        "op": "parse",
        "ok": False,
        "error_code": exc.code,
        "origin": apex,
        "records": [],
    }


def parse_zone(zone_text: str, origin: str, default_ttl: Optional[int] = None) -> Dict[str, Any]:
    """Parse a DNS master file into the documented report structure."""
    try:
        apex = normalize_origin(origin)
    except ZoneParseError:
        return {
            "op": "parse", "ok": False, "error_code": "SYNTAX_ERROR",
            "origin": origin if isinstance(origin, str) else "", "records": [],
        }

    if default_ttl is not None and (
        isinstance(default_ttl, bool) or not isinstance(default_ttl, int)
        or not 0 <= default_ttl <= MAX_TTL
    ):
        return {"op": "parse", "ok": False, "error_code": "SYNTAX_ERROR",
                "origin": apex, "records": []}

    cur_origin = apex
    cur_ttl: Optional[int] = default_ttl
    last_owner = apex
    records: List[Dict[str, Any]] = []

    try:
        logical = tokenize_zone(zone_text if isinstance(zone_text, str) else "")
    except ZoneParseError as exc:
        return _parse_failure(apex, exc)

    for lr in logical:
        tokens = [t for t in lr.tokens if t not in ("(", ")")]
        if not tokens:
            continue

        first = tokens[0]

        try:
            if not lr.owner_omitted and first.startswith("$"):
                directive = first.upper()
                if directive == "$ORIGIN":
                    if len(tokens) < 2:
                        raise ZoneParseError("SYNTAX_ERROR", "$ORIGIN requires a domain", lr.lineno)
                    cur_origin = normalize_name(tokens[1], cur_origin)
                    continue
                if directive == "$TTL":
                    if len(tokens) < 2:
                        raise ZoneParseError("SYNTAX_ERROR", "$TTL requires a duration", lr.lineno)
                    cur_ttl = parse_ttl_value(tokens[1])
                    continue
                raise ZoneParseError("SYNTAX_ERROR", f"unsupported directive: {first}", lr.lineno)

            if lr.owner_omitted:
                owner = last_owner
                header_tokens = tokens
            else:
                owner = normalize_name(first, cur_origin)
                last_owner = owner
                header_tokens = tokens[1:]

            if not header_tokens:
                raise ZoneParseError("SYNTAX_ERROR", "record has no TTL/class/type", lr.lineno)

            explicit_ttl, rclass, rtype, rdata_start = _parse_header(header_tokens)
            rest = header_tokens[rdata_start:]

            if explicit_ttl is not None:
                ttl = explicit_ttl
            elif cur_ttl is not None:
                ttl = cur_ttl
            else:
                raise ZoneParseError(
                    "MISSING_TTL",
                    "no explicit TTL and no $TTL/default_ttl in effect",
                    lr.lineno,
                )

            rdata = _parse_rdata(rtype, rest, cur_origin)
        except ZoneParseError as exc:
            if exc.line is None:
                exc.line = lr.lineno
            return _parse_failure(apex, exc)

        records.append({
            "owner": owner,
            "ttl": ttl,
            "rclass": rclass,
            "rtype": rtype,
            "rdata": rdata,
            "line": lr.lineno,
        })

    return {
        "op": "parse",
        "ok": True,
        "error_code": None,
        "origin": apex,
        "records": records,
    }


# ---------------------------------------------------------------------------
# Consistency audit (RFC 1034 / RFC 2181 / RFC 4592 / RFC 7505)
# ---------------------------------------------------------------------------

def _rdata_fingerprint(r: Dict[str, Any]) -> Tuple[Any, ...]:
    """Semantic-equality key for duplicate RR detection.

    Domain-valued fields are already canonical lower-case FQDNs (case
    insensitive per RFC 1035); TXT segments compare byte-for-byte as decoded
    character strings.
    """

    rt = r["rtype"]
    d = r["rdata"]
    if rt == "A":
        return ("A", d["address"])
    if rt == "AAAA":
        return ("AAAA", d["address"])
    if rt in ("NS", "CNAME", "PTR"):
        return (rt, d["target"])
    if rt == "MX":
        return ("MX", d["preference"], d["exchange"])
    if rt == "SRV":
        return ("SRV", d["priority"], d["weight"], d["port"], d["target"])
    if rt == "SOA":
        return ("SOA", d["mname"], d["rname"], d["serial"], d["refresh"],
                d["retry"], d["expire"], d["minimum"])
    if rt == "TXT":
        return ("TXT", tuple(d["strings"]))
    return (rt, d.get("raw", ""))


def _cname_loop_edges(cname_recs: List[Dict[str, Any]],
                      cname_by_owner: Dict[str, List[Dict[str, Any]]]) -> set:
    """Return the set of record ``id()`` values that lie on CNAME cycles.

    Walks each CNAME edge deterministically; when a walk revisits an owner the
    edges from the first occurrence of that owner to the revisit are exactly
    the cycle edges (so an alias leading *into* a cycle is not labelled a
    loop itself).
    """

    loop_ids: set = set()
    for start in cname_recs:
        pos: Dict[str, int] = {}
        path_recs: List[Dict[str, Any]] = []
        cur_owner = start["owner"]
        cur_rec = start
        while True:
            if cur_owner in pos:
                cycle_start = pos[cur_owner]
                for cyc in path_recs[cycle_start:]:
                    loop_ids.add(id(cyc))
                break
            pos[cur_owner] = len(path_recs)
            path_recs.append(cur_rec)
            nxt = cur_rec["rdata"].get("target")
            if nxt not in cname_by_owner:
                break
            cur_owner = nxt
            cur_rec = cname_by_owner[nxt][0]
    return loop_ids


def audit_zone(zone_text: str, origin: str, default_ttl: Optional[int] = None) -> Dict[str, Any]:
    """Parse then run the full RFC-based consistency diagnostic suite."""
    parsed = parse_zone(zone_text, origin, default_ttl)
    if not parsed["ok"]:
        return {
            "op": "audit",
            "ok": False,
            "error_code": parsed["error_code"],
            "record_count": 0,
            "issue_count": 0,
            "issues": [],
        }

    apex = parsed["origin"]
    records = parsed["records"]
    issues: List[Dict[str, Any]] = []

    def add(code: str, owner: str, rtype: str, target: Optional[str] = None) -> None:
        issues.append({"code": code, "owner": owner, "rtype": rtype, "target": target})

    # --- SOA_COUNT_ERROR: exactly one SOA at the apex, none elsewhere ------
    soa_recs = [r for r in records if r["rtype"] == "SOA"]
    apex_soa = [r for r in soa_recs if r["owner"] == apex]
    if len(apex_soa) != 1:
        add("SOA_COUNT_ERROR", apex, "SOA")
    for r in soa_recs:
        if r["owner"] != apex:
            add("SOA_COUNT_ERROR", r["owner"], "SOA")

    # --- OUT_OF_ZONE_OWNER and WILDCARD_INVALID (per record) --------------
    for r in records:
        if not is_in_zone(r["owner"], apex):
            add("OUT_OF_ZONE_OWNER", r["owner"], r["rtype"])
        if has_illegal_wildcard(r["owner"]):
            add("WILDCARD_INVALID", r["owner"], r["rtype"])

    # --- Indexes ------------------------------------------------------------
    by_owner: Dict[str, List[Dict[str, Any]]] = {}
    rrset: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
    for r in records:
        by_owner.setdefault(r["owner"], []).append(r)
        rrset.setdefault((r["owner"], r["rclass"], r["rtype"]), []).append(r)

    # --- CNAME_COEXISTENCE (DNSSEC meta records are allowed neighbours) ----
    cname_by_owner: Dict[str, List[Dict[str, Any]]] = {}
    allowed_neighbours = {"CNAME"} | DNSSEC_META_TYPES
    for owner, recs in by_owner.items():
        cnames = [r for r in recs if r["rtype"] == "CNAME"]
        if not cnames:
            continue
        cname_by_owner[owner] = cnames
        other_types = [r for r in recs if r["rtype"] not in allowed_neighbours]
        if len(cnames) > 1 or other_types:
            add("CNAME_COEXISTENCE", owner, "CNAME")

    # --- CNAME_LOOP / CNAME_CHAIN ------------------------------------------
    all_cnames = [r for cs in cname_by_owner.values() for r in cs]
    loop_ids = _cname_loop_edges(all_cnames, cname_by_owner)
    for r in all_cnames:
        target = r["rdata"]["target"]
        if id(r) in loop_ids:
            add("CNAME_LOOP", r["owner"], "CNAME", target)
        elif target in cname_by_owner:
            # Non-loop CNAME whose immediate target is another in-zone CNAME.
            add("CNAME_CHAIN", r["owner"], "CNAME", target)

    # --- CNAME_TARGET_VIOLATION: NS/MX/SRV must not point at a CNAME ------
    for r in records:
        rt = r["rtype"]
        d = r["rdata"]
        target: Optional[str] = None
        if rt == "MX":
            # RFC 7505 Null MX: preference 0, exchange "." is exempt.
            if d.get("preference") == 0 and d.get("exchange") == ".":
                continue
            target = d.get("exchange")
        elif rt == "SRV":
            # Null SRV (RFC 2782 style "0 0 0 .") is exempt.
            if (d.get("priority") == 0 and d.get("weight") == 0
                    and d.get("port") == 0 and d.get("target") == "."):
                continue
            target = d.get("target")
        elif rt == "NS":
            target = d.get("target")
        if target is not None and target in cname_by_owner:
            add("CNAME_TARGET_VIOLATION", r["owner"], rt, target)

    # --- TTL_MISMATCH and DUPLICATE_RR per RRset --------------------------
    for (owner, _rclass, rtype), recs in rrset.items():
        if len({r["ttl"] for r in recs}) > 1:
            add("TTL_MISMATCH", owner, rtype)
        fingerprints = [_rdata_fingerprint(r) for r in recs]
        if len(set(fingerprints)) < len(fingerprints):
            add("DUPLICATE_RR", owner, rtype)

    # --- DANGLING_NS_GLUE: in-bailiwick delegation NS without A/AAAA -------
    address_owners = {r["owner"] for r in records if r["rtype"] in ("A", "AAAA")}
    for r in records:
        if r["rtype"] != "NS":
            continue
        owner = r["owner"]
        if owner == apex or not is_in_zone(owner, apex):
            continue  # only non-apex, in-zone delegation points
        ns_target = r["rdata"]["target"]
        in_bailiwick = ns_target == owner or ns_target.endswith("." + owner)
        if in_bailiwick and ns_target not in address_owners:
            add("DANGLING_NS_GLUE", owner, "NS", ns_target)

    # --- Deterministic sort + dedup per the README contract ----------------
    seen: set = set()
    unique: List[Dict[str, Any]] = []
    ordered = sorted(
        issues,
        key=lambda x: (x["code"], x["owner"], x["rtype"], x["target"] or ""),
    )
    for item in ordered:
        key = (item["code"], item["owner"], item["rtype"], item["target"] or "")
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)

    return {
        "op": "audit",
        "ok": len(unique) == 0,
        "error_code": None,
        "record_count": len(records),
        "issue_count": len(unique),
        "issues": unique,
    }



def run_operations(operations: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for item in operations:
        op = item.get("op")
        origin = item.get("origin", ".")
        default_ttl = item.get("default_ttl")
        zone_text = item.get("zone_text", "")
        if op == "parse":
            out.append(parse_zone(zone_text, origin, default_ttl))
        elif op == "audit":
            out.append(audit_zone(zone_text, origin, default_ttl))
        else:
            raise ValueError(f"unsupported op: {op}")
    return out
