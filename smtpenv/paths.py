"""RFC 5321 envelope path parsing and domain / address-literal validation.

The public entry point is :func:`parse_path`, which validates a bracketed
SMTP envelope path (``<...>``) for the ``mail_from`` or ``rcpt_to`` role and
returns a normalized description::

    {"ok": bool, "normalized": str | None, "local_part": str | None,
     "domain": str | None, "error": str | None}

Only schema-level misuse (a non-string ``raw`` or an unknown ``role``) raises
:class:`SmtpSchemaError`; every syntactic rejection is reported through the
returned ``ok=False`` mapping.
"""

import ipaddress
import re

__all__ = ["SmtpSchemaError", "parse_path", "normalize_domain"]


class SmtpSchemaError(ValueError):
    """Raised on invalid case or config schema."""


# RFC 5322 atext (the atom characters allowed in a dot-atom local-part),
# restricted to ASCII as required by the RFC 5321 path grammar.
_ATEXT_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+$")
_DNS_LABEL_RE = re.compile(r"^[A-Za-z0-9-]+$")
_DIGITS_RE = re.compile(r"^[0-9]+$")

MAX_LOCAL_PART_BYTES = 64
MAX_DOMAIN_OCTETS = 253
MAX_DNS_LABEL_OCTETS = 63


def _fail(error):
    return {
        "ok": False,
        "normalized": None,
        "local_part": None,
        "domain": None,
        "error": error,
    }


def _ok(normalized, local_part, domain):
    return {
        "ok": True,
        "normalized": normalized,
        "local_part": local_part,
        "domain": domain,
        "error": None,
    }


def _valid_dns_domain(domain):
    """Validate a standard DNS domain per the repository's RFC 5321 summary."""
    if not domain:
        return False
    if len(domain.encode("ascii", "replace")) > MAX_DOMAIN_OCTETS:
        return False
    labels = domain.split(".")
    for label in labels:
        if not 1 <= len(label) <= MAX_DNS_LABEL_OCTETS:
            return False
        if label[0] == "-" or label[-1] == "-":
            return False
        if _DNS_LABEL_RE.match(label) is None:
            return False
    return True


def _normalize_ipv4_literal(literal):
    """Strict ``a.b.c.d`` IPv4 literal: four octets, no leading zeros."""
    parts = literal.split(".")
    if len(parts) != 4:
        return None
    octets = []
    for part in parts:
        if _DIGITS_RE.match(part) is None:
            return None
        if len(part) > 1 and part[0] == "0":
            return None  # leading zeros are forbidden
        value = int(part)
        if value > 255:
            return None
        octets.append(str(value))
    return ".".join(octets)


def _normalize_ipv6_literal(addr):
    """Validate an IPv6 address and return its RFC 5952 lowercase form."""
    if not addr or "%" in addr:  # no zone identifiers in SMTP literals
        return None
    try:
        ip = ipaddress.IPv6Address(addr)
    except ValueError:
        return None
    return ip.compressed.lower()


def normalize_domain(text):
    """Validate a domain or bracketed address literal.

    Returns the normalized representation (lower-cased DNS domain, canonical
    ``[a.b.c.d]`` IPv4 literal or RFC 5952 canonical ``[IPv6:...]`` literal)
    or ``None`` when ``text`` is not a valid RFC 5321 domain/literal.
    """
    if not isinstance(text, str) or not text:
        return None
    if text[0] == "[" and text[-1] == "]":
        literal = text[1:-1]
        if literal[:5].upper() == "IPV6:":
            canonical = _normalize_ipv6_literal(literal[5:])
            if canonical is None:
                return None
            return "[IPv6:" + canonical + "]"
        ipv4 = _normalize_ipv4_literal(literal)
        if ipv4 is not None:
            return "[" + ipv4 + "]"
        return None
    if _valid_dns_domain(text):
        return text.lower()
    return None


def _parse_local_part(text):
    """Parse the local-part prefix of a mailbox.

    Returns ``(raw_token, decoded_value, next_index)`` where ``next_index``
    is the position of the ``@`` separator (for a quoted-string it points
    just past the closing quote).  ``None`` is returned on syntax error.
    """
    if not text:
        return None

    if text[0] == '"':
        # Quoted-string: printable ASCII (0x20..0x7E) with quoted-pairs
        # (notably \" and \\).  The raw token, including quotes and escape
        # sequences, is preserved as the normalized local-part text.
        n = len(text)
        i = 1
        decoded = []
        closed = False
        while i < n:
            ch = text[i]
            code = ord(ch)
            if ch == "\\":
                if i + 1 >= n:
                    return None  # dangling escape
                nxt = text[i + 1]
                if not 0x20 <= ord(nxt) <= 0x7E:
                    return None
                decoded.append(nxt)
                i += 2
                continue
            if ch == '"':
                closed = True
                i += 1
                break
            if not 0x20 <= code <= 0x7E:
                return None  # only printable ASCII inside quotes
            decoded.append(ch)
            i += 1
        if not closed:
            return None  # unterminated quoted string
        return text[:i], "".join(decoded), i

    # Dot-atom: atext segments joined by single dots.  '@' is not an atext
    # character, so the separator can be located with a plain search.
    at = text.find("@")
    if at <= 0:
        return None
    local = text[:at]
    segments = local.split(".")
    for segment in segments:
        if not segment or _ATEXT_RE.match(segment) is None:
            return None  # empty segment (leading/trailing/consecutive dot)
    return local, local, at


def _parse_mailbox(mailbox):
    """Parse ``local-part@domain`` (quote aware).

    Returns ``(local_part_raw, normalized_domain)`` or ``None``.
    """
    parsed = _parse_local_part(mailbox)
    if parsed is None:
        return None
    local_part, _decoded, at = parsed
    if at >= len(mailbox) or mailbox[at] != "@":
        return None
    domain_text = mailbox[at + 1:]
    if not domain_text:
        return None
    domain = normalize_domain(domain_text)
    if domain is None:
        return None
    if len(local_part.encode("utf-8")) > MAX_LOCAL_PART_BYTES:
        return None
    return local_part, domain


def parse_path(raw, role="mail_from"):
    """Validate and normalize one RFC 5321 envelope path.

    ``role`` is ``"mail_from"`` (accepts the empty reverse path ``<>``) or
    ``"rcpt_to"`` (rejects ``<>`` but accepts the domainless ``postmaster``
    mailbox).
    """
    if not isinstance(raw, str):
        raise SmtpSchemaError("raw path must be a string")
    if role not in ("mail_from", "rcpt_to"):
        raise SmtpSchemaError("role must be 'mail_from' or 'rcpt_to'")

    text = raw.strip()
    if len(text) < 2 or text[0] != "<" or text[-1] != ">":
        return _fail("path must be enclosed in '<' and '>'")
    content = text[1:-1]

    # Empty reverse path: only legal as MAIL FROM:<>.
    if content == "":
        if role == "mail_from":
            return _ok("", "", "")
        return _fail("empty reverse path <> is not allowed for rcpt_to")

    mailbox = content

    # Optional obsolete source route: "@hop1,@hop2:mailbox".  The route is
    # validated hop by hop and stripped before the mailbox is checked.
    if content.startswith("@"):
        colon = content.find(":")
        if colon <= 0:
            return _fail("invalid source route: expected '@hop,...:' prefix")
        route = content[:colon]
        mailbox = content[colon + 1:]
        for hop in route.split(","):
            if not hop.startswith("@") or normalize_domain(hop[1:]) is None:
                return _fail("invalid source route hop: %r" % hop)
        if not mailbox:
            return _fail("source route has no mailbox after ':'")

    parsed = _parse_mailbox(mailbox)
    if parsed is None:
        # Domainless postmaster is a required recipient mailbox.
        if role == "rcpt_to" and mailbox.lower() == "postmaster":
            return _ok("postmaster", "postmaster", "")
        if role == "rcpt_to":
            return _fail("invalid rcpt_to path syntax")
        return _fail("invalid mail_from path syntax")

    local_part, domain = parsed
    return _ok("%s@%s" % (local_part, domain), local_part, domain)
