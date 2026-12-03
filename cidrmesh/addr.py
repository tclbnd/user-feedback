"""Strict RFC 4632 / RFC 4291 / RFC 5952 address and CIDR lexer/parser.

The parser is intentionally self-contained (no :mod:`ipaddress`) so that every
lexical rule demanded by the repository conventions can be enforced directly:

* IPv4: exactly four decimal octets, no leading zeros, no shorthand forms.
* IPv6: eight 16-bit hex groups with at most one ``::`` that must compress at
  least one whole zero group; a strict IPv4 address may only occupy the final
  32 bits; zone indices and whitespace are rejected.
* Prefix lengths are canonical decimal (``0`` or ``[1-9][0-9]*``).
* Canonical rendering follows RFC 5952 (lowercase, longest leftmost run of at
  least two zero groups compressed, embedded IPv4 always rendered as hex).
"""

_DIGITS = frozenset("0123456789")
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
# The top 96 bits of an IPv4-mapped IPv6 address are 0000...0000:FFFF.
_MAPPED_TOP96 = 0xFFFF


class CidrMeshError(ValueError):
    """Raised when an input case violates schema expectations."""


class _LexError(ValueError):
    """Internal error: bare address text violates the lexical grammar."""


class _CidrError(Exception):
    """Internal error: CIDR text failed with a deterministic error code."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class _Network:
    """Internal masked network representation used by the routing engine."""

    __slots__ = ("version", "value", "prefix_len", "width")

    def __init__(self, version, value, prefix_len, width=None):
        self.version = version
        self.width = width if width is not None else (32 if version == 4 else 128)
        self.value = value
        self.prefix_len = prefix_len

    @property
    def host_mask(self):
        return (1 << (self.width - self.prefix_len)) - 1

    @property
    def last_address(self):
        return self.value | self.host_mask

    @property
    def canonical(self):
        return format_address(self.version, self.value) + "/" + str(self.prefix_len)

    def contains_addr(self, version, value):
        if version != self.version:
            return False
        return self.value <= value <= self.last_address

    def contains_net(self, other):
        if other.version != self.version:
            return False
        return self.value <= other.value and other.last_address <= self.last_address


# ---------------------------------------------------------------------------
# Bare address lexing
# ---------------------------------------------------------------------------

def _all_ascii(text, alphabet):
    return bool(text) and all(ch in alphabet for ch in text)


def _parse_ipv4(text):
    parts = text.split(".")
    if len(parts) != 4:
        raise _LexError("IPv4 requires exactly four dot-separated octets")
    value = 0
    for part in parts:
        if not _all_ascii(part, _DIGITS) or len(part) > 3:
            raise _LexError("IPv4 octet must be 1-3 ASCII decimal digits")
        if len(part) > 1 and part[0] == "0":
            raise _LexError("IPv4 leading-zero octets are forbidden")
        if int(part) > 255:
            raise _LexError("IPv4 octet out of range")
        value = (value << 8) | int(part)
    return 4, value


def _parse_hex_group(part):
    if not _all_ascii(part, _HEX_DIGITS) or len(part) > 4:
        raise _LexError("IPv6 group must be 1-4 hexadecimal digits")
    return int(part, 16)


def _expand_groups(parts, embedded_v4_allowed):
    """Expand colon pieces into 16-bit groups; final piece may be IPv4."""
    groups = []
    last_index = len(parts) - 1
    for index, part in enumerate(parts):
        if "." in part:
            if not embedded_v4_allowed or index != last_index:
                raise _LexError("embedded IPv4 is only allowed as the final 32 bits")
            _, v4_value = _parse_ipv4(part)
            groups.append((v4_value >> 16) & 0xFFFF)
            groups.append(v4_value & 0xFFFF)
        else:
            groups.append(_parse_hex_group(part))
    return groups


def _parse_ipv6(text):
    if not text or any(ch.isspace() for ch in text) or "%" in text:
        raise _LexError("IPv6 must be non-empty without whitespace or zone index")
    if text.count("::") > 1:
        raise _LexError("IPv6 allows at most one '::'")

    if "::" in text:
        left, right = text.split("::", 1)
        left_parts = left.split(":") if left else []
        right_parts = right.split(":") if right else []
        # An embedded IPv4 address is only legal in the final right-hand piece.
        left_groups = _expand_groups(left_parts, embedded_v4_allowed=False)
        right_groups = _expand_groups(right_parts, embedded_v4_allowed=True)
        explicit = len(left_groups) + len(right_groups)
        if explicit > 7:
            raise _LexError("'::' must compress at least one full 16-bit zero group")
        groups = left_groups + [0] * (8 - explicit) + right_groups
    else:
        parts = text.split(":")
        groups = _expand_groups(parts, embedded_v4_allowed=True)
        if len(groups) != 8:
            raise _LexError("IPv6 without '::' must have exactly eight groups")

    value = 0
    for group in groups:
        value = (value << 16) | group
    return 6, value


def _parse_address_text(text):
    if not isinstance(text, str):
        raise _LexError("address must be a string")
    if any(ch.isspace() for ch in text) or "%" in text:
        raise _LexError("whitespace and zone indices are forbidden")
    has_colon = ":" in text
    has_dot = "." in text
    if has_dot and not has_colon:
        return _parse_ipv4(text)
    if has_colon:
        return _parse_ipv6(text)
    raise _LexError("unrecognised address family")


def parse_address(text):
    """Parse a strict bare IPv4/IPv6 address into a (version, integer) tuple."""
    return _parse_address_text(text)


# ---------------------------------------------------------------------------
# RFC 5952 canonical rendering
# ---------------------------------------------------------------------------

def format_address(version, value):
    """Render an address integer in canonical RFC 5952 / dotted-decimal form."""
    if version == 4:
        return ".".join(str((value >> shift) & 0xFF) for shift in (24, 16, 8, 0))
    if version != 6:
        raise CidrMeshError("unknown IP version")

    groups = [(value >> shift) & 0xFFFF for shift in range(112, -1, -16)]
    # Longest contiguous run of >= 2 zero groups; leftmost wins on ties.
    best_start = -1
    best_len = 0
    index = 0
    while index < 8:
        if groups[index] != 0:
            index += 1
            continue
        end = index
        while end < 8 and groups[end] == 0:
            end += 1
        run_len = end - index
        if run_len >= 2 and run_len > best_len:
            best_start = index
            best_len = run_len
        index = end

    rendered = [format(group, "x") for group in groups]
    if best_len == 0:
        return ":".join(rendered)
    head = ":".join(rendered[:best_start])
    tail = ":".join(rendered[best_start + best_len:])
    return head + "::" + tail


# ---------------------------------------------------------------------------
# Strict CIDR parsing
# ---------------------------------------------------------------------------

_FAILURE_TEMPLATE = dict(
    ok=False, version=None, network=None, prefix_len=None,
    first_address=None, last_address=None, address_count=None,
    is_ipv4_mapped=None, mapped_ipv4=None,
)


def _failure(code):
    result = dict(_FAILURE_TEMPLATE)
    result["error_code"] = code
    return result


def _parse_prefix_length(text, width):
    # Canonical decimal: "0" or "[1-9][0-9]*" — no signs, no leading zeros.
    if not _all_ascii(text, _DIGITS) or (len(text) > 1 and text[0] == "0"):
        raise _CidrError("INVALID_PREFIX")
    prefix_len = int(text)
    if prefix_len > width:
        raise _CidrError("INVALID_PREFIX")
    return prefix_len


def _parse_network(text, strict_host_bits):
    """Parse CIDR text into a masked _Network or raise _CidrError."""
    if text.count("/") != 1:
        raise _CidrError("INVALID_PREFIX")
    address_text, length_text = text.split("/", 1)
    try:
        version, value = _parse_address_text(address_text)
    except _LexError as exc:
        raise _CidrError("INVALID_ADDRESS") from exc

    width = 32 if version == 4 else 128
    prefix_len = _parse_prefix_length(length_text, width)
    host_mask = (1 << (width - prefix_len)) - 1
    if strict_host_bits and (value & host_mask):
        raise _CidrError("NON_ZERO_HOST_BITS")
    return _Network(version, value & ~host_mask, prefix_len, width)


def parse_cidr(cidr, strict_host_bits=True):
    """Strictly parse a CIDR string, returning the documented result dict."""
    if not isinstance(cidr, str):
        raise CidrMeshError("cidr must be a string")
    try:
        net = _parse_network(cidr, strict_host_bits)
    except _CidrError as err:
        return _failure(err.code)

    is_mapped = (
        net.version == 6
        and net.prefix_len >= 96
        and (net.value >> 32) == _MAPPED_TOP96
    )
    mapped_ipv4 = None
    if is_mapped:
        embedded = format_address(4, net.value & 0xFFFFFFFF)
        mapped_ipv4 = embedded + "/" + str(net.prefix_len - 96)

    return dict(
        ok=True,
        version=net.version,
        network=net.canonical,
        prefix_len=net.prefix_len,
        first_address=format_address(net.version, net.value),
        last_address=format_address(net.version, net.last_address),
        address_count=1 << (net.width - net.prefix_len),
        is_ipv4_mapped=is_mapped,
        mapped_ipv4=mapped_ipv4,
        error_code=None,
    )
