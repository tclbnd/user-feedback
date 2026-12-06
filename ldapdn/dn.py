"""Strict RFC 4514 LDAP DN parsing, canonicalization, comparison and subtree checks."""
from __future__ import annotations

import re


class LdapDnError(ValueError):
    """Raised on invalid LDAP DN or operation payload."""


# RFC 4512 §1.4 / RFC 4514 §3 attribute type description.
_DESCR_RE = re.compile(r"[A-Za-z][A-Za-z0-9-]*")
_NUMERICOID_RE = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*))*")

# RFC 4514 §3: characters that must be escaped anywhere in a value.
_SPECIALS = set(',+"\\<>;=')

# Well-known attribute OIDs mapped to their lowercase short names.
_OID_SHORT_NAMES = {
    "2.5.4.3": "cn",
    "2.5.4.5": "serialnumber",
    "2.5.4.6": "c",
    "2.5.4.7": "l",
    "2.5.4.8": "st",
    "2.5.4.9": "street",
    "2.5.4.10": "o",
    "2.5.4.11": "ou",
    "0.9.2342.19200300.100.1.1": "uid",
    "0.9.2342.19200300.100.1.25": "dc",
}

_HEX_DIGITS = set("0123456789abcdefABCDEF")


def _is_descr(text: str) -> bool:
    return bool(text) and _DESCR_RE.fullmatch(text) is not None


def _is_numericoid(text: str) -> bool:
    return bool(text) and _NUMERICOID_RE.fullmatch(text) is not None


def _normalize_type(raw_type: str) -> str:
    """Map an attribute type to its canonical form per repository rules."""
    if _is_numericoid(raw_type):
        return _OID_SHORT_NAMES.get(raw_type, raw_type)
    if _is_descr(raw_type):
        return raw_type.lower()
    raise LdapDnError(f"invalid attribute type: {raw_type!r}")


def _decode_hex_pairs(hexstr: str, context: str) -> str:
    """Decode a run of hex pairs as strict UTF-8."""
    if len(hexstr) % 2 != 0:
        raise LdapDnError(f"odd number of hex digits in {context}")
    data = bytes(int(hexstr[i:i + 2], 16) for i in range(0, len(hexstr), 2))
    try:
        return data.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise LdapDnError(f"invalid UTF-8 in escaped bytes of {context}") from exc


def _parse_hex_value(dn: str, pos: int) -> tuple[str, int]:
    """Parse '#hexstring' starting at pos (dn[pos] == '#')."""
    pos += 1
    start = pos
    while pos < len(dn) and dn[pos] in _HEX_DIGITS:
        pos += 1
    hexstr = dn[start:pos]
    if not hexstr:
        raise LdapDnError("empty hexstring after '#'")
    if len(hexstr) % 2 != 0:
        raise LdapDnError("odd number of hex digits in BER hexstring")
    return "#" + hexstr.lower(), pos


def _parse_string_value(dn: str, pos: int) -> tuple[str, int]:
    """Parse a regular (non-hex) attribute value starting at pos."""
    out: list[str] = []
    pending_hex: list[str] = []  # consecutive \HH escapes, decoded as one UTF-8 run

    def flush_hex() -> None:
        if pending_hex:
            out.append(_decode_hex_pairs("".join(pending_hex), "attribute value"))
            pending_hex.clear()

    while pos < len(dn):
        ch = dn[pos]
        if ch in ",+":
            break
        if ch in '<>;="':
            # RFC 4514 §3: specials may only appear escaped in a value.
            raise LdapDnError(f"unescaped special character {ch!r} in attribute value")
        if ch == "\\":
            if pos + 1 >= len(dn):
                raise LdapDnError("trailing backslash in attribute value")
            nxt = dn[pos + 1]
            if nxt in _HEX_DIGITS:
                if pos + 2 >= len(dn) or dn[pos + 2] not in _HEX_DIGITS:
                    raise LdapDnError("incomplete hex escape in attribute value")
                pending_hex.append(dn[pos + 1:pos + 3])
                pos += 3
                continue
            # RFC 4514 §3: only specials, backslash, space and '#' may be
            # escaped directly; anything else must use the \HH form.
            if nxt in _SPECIALS or nxt in (" ", "#"):
                flush_hex()
                out.append(nxt)
                pos += 2
                continue
            raise LdapDnError(f"invalid escape sequence '\\{nxt}' in attribute value")
        flush_hex()
        out.append(ch)
        pos += 1
    flush_hex()
    return "".join(out), pos


def _parse_ava(dn: str, pos: int) -> tuple[dict, int]:
    """Parse one AttributeTypeAndValue starting at pos."""
    start = pos
    while pos < len(dn) and dn[pos] != "=":
        if dn[pos] in ",+\\":
            raise LdapDnError(f"invalid attribute type in {dn[start:]!r}")
        pos += 1
    raw_type = dn[start:pos]
    if pos >= len(dn):
        raise LdapDnError(f"missing '=' after attribute type {raw_type!r}")
    if not raw_type:
        raise LdapDnError("empty attribute type")
    norm_type = _normalize_type(raw_type)
    pos += 1  # consume '='
    if pos < len(dn) and dn[pos] == "#":
        value, pos = _parse_hex_value(dn, pos)
        is_hex = True
    else:
        value, pos = _parse_string_value(dn, pos)
        is_hex = False
    return {"type": norm_type, "raw_type": raw_type, "value": value, "is_hex": is_hex}, pos


def parse_dn(dn_str: str) -> list[list[dict]]:
    """Parse an RFC 4514 DN string into a list of RDNs (most specific first).

    The empty string denotes the Root DSE and parses to [].  Each RDN is a
    list of AVA dicts sorted by (type, is_hex, value).
    """
    if not isinstance(dn_str, str):
        raise LdapDnError("dn must be a string")
    if dn_str == "":
        return []
    rdns: list[list[dict]] = []
    pos = 0
    n = len(dn_str)
    while pos < n:
        rdn: list[dict] = []
        while True:
            ava, pos = _parse_ava(dn_str, pos)
            rdn.append(ava)
            if pos < n and dn_str[pos] == "+":
                pos += 1
                if pos >= n:
                    raise LdapDnError("dangling '+' at end of DN")
                continue
            break
        seen = {a["type"] for a in rdn}
        if len(seen) != len(rdn):
            raise LdapDnError("duplicate attribute type within one RDN")
        rdn.sort(key=lambda a: (a["type"], a["is_hex"], a["value"]))
        rdns.append(rdn)
        if pos >= n:
            break
        if dn_str[pos] != ",":
            raise LdapDnError(f"unexpected character {dn_str[pos]!r} in DN")
        pos += 1
        if pos >= n:
            raise LdapDnError("dangling ',' at end of DN")
    return rdns


def _escape_value(value: str) -> str:
    """Escape a decoded value per RFC 4514 §2.4 minimal escaping rules."""
    out: list[str] = []
    last = len(value) - 1
    for i, ch in enumerate(value):
        code = ord(ch)
        if ch in _SPECIALS or (ch == "#" and i == 0) or (ch == " " and (i == 0 or i == last)):
            out.append("\\" + ch)
        elif code < 0x20 or code == 0x7F:
            out.append("\\%02x" % code)
        else:
            out.append(ch)
    return "".join(out)


def canonicalize_dn(dn_str: str) -> str:
    """Return the canonical RFC 4514 string form of a DN."""
    rdns = parse_dn(dn_str)
    parts = []
    for rdn in rdns:
        avas = []
        for a in rdn:
            if a["is_hex"]:
                avas.append(f"{a['type']}={a['value']}")
            else:
                avas.append(f"{a['type']}={_escape_value(a['value'])}")
        parts.append("+".join(avas))
    return ",".join(parts)


def _normalize_value(value: str) -> str:
    """RFC 4517 caseIgnoreMatch-style normalization: collapse whitespace, casefold."""
    return " ".join(value.split()).casefold()


def _ava_key(ava: dict) -> tuple:
    if ava["is_hex"]:
        return (ava["type"], True, ava["value"])
    return (ava["type"], False, _normalize_value(ava["value"]))


def _rdn_key(rdn: list[dict]) -> frozenset:
    return frozenset(_ava_key(a) for a in rdn)


def dn_equals(left: str, right: str) -> bool:
    """Return True when two DNs are equal per RFC 4514 / RFC 4517 semantics."""
    l_rdns = parse_dn(left)
    r_rdns = parse_dn(right)
    if len(l_rdns) != len(r_rdns):
        return False
    return all(_rdn_key(a) == _rdn_key(b) for a, b in zip(l_rdns, r_rdns))


def is_ancestor(ancestor: str, target: str, strict: bool = False) -> bool:
    """Return True when `ancestor` is an ancestor subtree of `target`.

    The Root DSE ("") is an ancestor of every DN.  With strict=True a DN is
    not considered its own ancestor.
    """
    if not isinstance(strict, bool):
        raise LdapDnError("strict must be a bool")
    a_rdns = parse_dn(ancestor)
    t_rdns = parse_dn(target)
    if strict and len(a_rdns) >= len(t_rdns):
        return False
    if len(a_rdns) > len(t_rdns):
        return False
    offset = len(t_rdns) - len(a_rdns)
    return all(_rdn_key(a) == _rdn_key(t) for a, t in zip(a_rdns, t_rdns[offset:]))


def _require_str(item: dict, key: str) -> str:
    value = item.get(key)
    if not isinstance(value, str):
        raise LdapDnError(f"field {key!r} must be a string")
    return value


def evaluate_case(payload: dict) -> dict:
    """Validate a case payload and execute all of its operations in order."""
    if not isinstance(payload, dict):
        raise LdapDnError("case payload must be an object")
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise LdapDnError("invalid case name")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise LdapDnError("operations must be a non-empty list")
    results = []
    for item in ops:
        if not isinstance(item, dict):
            raise LdapDnError("operation must be an object")
        op = item.get("op")
        if op == "parse":
            dn = _require_str(item, "dn")
            results.append({"op": "parse", "rdns": parse_dn(dn), "canonical": canonicalize_dn(dn)})
        elif op == "canonicalize":
            dn = _require_str(item, "dn")
            results.append({"op": "canonicalize", "canonical": canonicalize_dn(dn)})
        elif op == "equals":
            left = _require_str(item, "left")
            right = _require_str(item, "right")
            results.append({"op": "equals", "equal": dn_equals(left, right)})
        elif op == "is_ancestor":
            ancestor = _require_str(item, "ancestor")
            target = _require_str(item, "target")
            strict = item.get("strict", False)
            if not isinstance(strict, bool):
                raise LdapDnError("strict must be a bool")
            results.append({"op": "is_ancestor", "is_ancestor": is_ancestor(ancestor, target, strict)})
        else:
            raise LdapDnError(f"unsupported op: {op!r}")
    return {"name": name, "valid": True, "results": results, "error": None}
