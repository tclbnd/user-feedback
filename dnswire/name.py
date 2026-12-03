"""DNS domain-name wire decoding and RFC 4034 canonicalization helpers.

Implements the label/pointer rules of RFC 1035 §2.3.1, §2.3.4 and §4.1.4:

* standard labels are 1..63 octets long and must not run past the packet;
* the ``01`` and ``10`` high-bit label encodings are reserved and rejected;
* compression pointers are bounds-checked, may never form a loop and may only
  jump forward when the caller explicitly opts in;
* the fully expanded name may not exceed 255 wire octets.
"""


class DnsWireError(ValueError):
    """Raised for malformed DNS wire data or invalid test-case schema.

    ``code`` is a stable machine-readable identifier (e.g. ``pointer_loop``)
    which is surfaced verbatim as the ``error_code`` of structured results.
    """

    def __init__(self, code, message=None):
        self.code = code
        super().__init__(message if message is not None else code)


#: RFC 1035 §2.3.4 maximum wire length of a fully expanded domain name.
MAX_NAME_WIRE = 255
#: RFC 1035 §2.3.1 maximum length of a single label.
MAX_LABEL_LEN = 63
#: Defensive bound on compression-pointer chains (RFC 1035 §4.1.4).
MAX_POINTER_HOPS = 32


def decode_name(packet, offset, allow_forward_pointers=False, allow_compression=True):
    """Decode a (possibly compressed) domain name beginning at ``offset``.

    Returns ``(name, end_offset)``; ``end_offset`` is the position immediately
    after the name's *own* wire encoding, so a terminating compression pointer
    ends at the two pointer bytes. Label octets are preserved verbatim
    (latin-1); case folding is handled separately by
    :func:`canonicalize_name`.

    All malformed inputs raise :class:`DnsWireError` carrying one of the
    stable error codes: ``truncated_name``, ``invalid_label_type``,
    ``pointer_out_of_bounds``, ``pointer_loop``, ``forward_pointer``,
    ``pointer_limit``, ``forbidden_compression`` or ``name_too_long``.
    """
    if not isinstance(offset, int) or offset < 0 or offset > len(packet):
        raise DnsWireError("truncated_name", "name offset lies outside the packet")

    labels = []
    wire_len = 0
    pos = offset
    hops = 0
    # Offsets reached by following a compression pointer. A target already in
    # this set (or equal to the pointer's own offset) is a loop; ordinary
    # label-walk offsets are deliberately excluded so a backward pointer may
    # legitimately reuse an earlier name (RFC 1035 §4.1.4).
    jump_targets = set()
    # End of the name's *own* wire encoding: two octets after a compression
    # pointer, otherwise one octet after the root zero.
    name_end = None

    while True:
        if pos >= len(packet):
            raise DnsWireError("truncated_name", "name is not terminated inside the packet")

        length = packet[pos]
        if length == 0:
            # Root terminator: one zero octet in the wire form.
            wire_len += 1
            if wire_len > MAX_NAME_WIRE:
                raise DnsWireError("name_too_long", "expanded name exceeds 255 wire octets")
            name = ".".join(labels) + "." if labels else "."
            return name, (pos + 1) if name_end is None else name_end

        kind = length & 0xC0
        if kind == 0xC0:
            if not allow_compression:
                raise DnsWireError(
                    "forbidden_compression",
                    "compression pointers are not permitted in this name",
                )
            if pos + 1 >= len(packet):
                raise DnsWireError(
                    "truncated_name", "compression pointer is missing its second byte"
                )
            ptr = ((length & 0x3F) << 8) | packet[pos + 1]
            if ptr >= len(packet):
                raise DnsWireError(
                    "pointer_out_of_bounds",
                    "compression pointer targets an offset past the packet",
                )
            if ptr == pos or ptr in jump_targets:
                raise DnsWireError("pointer_loop", "compression pointer forms a loop")
            if not allow_forward_pointers and ptr > pos:
                raise DnsWireError(
                    "forward_pointer", "forward compression pointer is not enabled"
                )
            if hops >= MAX_POINTER_HOPS:
                raise DnsWireError(
                    "pointer_limit", "more than 32 compression pointer hops in one name"
                )
            if name_end is None:
                name_end = pos + 2
            hops += 1
            jump_targets.add(ptr)
            pos = ptr
            continue

        if kind in (0x40, 0x80):
            raise DnsWireError(
                "invalid_label_type", f"reserved label type 0x{length:02x} is not supported"
            )

        # Standard label: the two high bits are zero, so length is 1..63.
        end = pos + 1 + length
        if end > len(packet):
            raise DnsWireError("truncated_name", "label body runs past the packet end")
        wire_len += 1 + length
        if wire_len > MAX_NAME_WIRE:
            raise DnsWireError("name_too_long", "expanded name exceeds 255 wire octets")
        labels.append(packet[pos + 1 : end].decode("latin-1"))
        pos = end


def canonicalize_name(name):
    """RFC 4034 §6.2: lowercase ASCII ``A-Z``; every other octet is untouched."""
    if not isinstance(name, str):
        raise DnsWireError("invalid_name", "canonicalize_name expects a decoded name string")
    return name.encode("latin-1").lower().decode("latin-1")


def canonical_name_wire(name):
    """Encode the canonical (lowercase, uncompressed) wire form of ``name``."""
    if name == ".":
        return b"\x00"
    out = bytearray()
    for label in name.rstrip(".").split("."):
        raw = canonicalize_name(label).encode("latin-1")
        if not raw or len(raw) > MAX_LABEL_LEN:
            raise DnsWireError("invalid_label", "label is empty or longer than 63 octets")
        out.append(len(raw))
        out.extend(raw)
    out.append(0)
    if len(out) > MAX_NAME_WIRE:
        raise DnsWireError("name_too_long", "canonical name exceeds 255 wire octets")
    return bytes(out)
