"""Basic DNS domain name decoder prototype."""


class DnsWireError(ValueError):
    """Raised on invalid DNS wire test-case schema."""


def decode_name(packet, offset, allow_forward_pointers=False, allow_compression=True):
    labels = []
    pos = offset
    while pos < len(packet):
        length = packet[pos]
        if length == 0:
            pos += 1
            return (".".join(labels) + ".") if labels else ".", pos
        if (length & 0xC0) == 0xC0:
            ptr = ((length & 0x3F) << 8) | packet[pos + 1]
            sub_name, _ = decode_name(packet, ptr, allow_forward_pointers, allow_compression)
            if sub_name != ".":
                labels.append(sub_name[:-1])
            return (".".join(labels) + ".") if labels else ".", pos + 2
        pos += 1
        labels.append(packet[pos : pos + length].decode("ascii"))
        pos += length
    return (".".join(labels) + ".") if labels else ".", pos


def canonicalize_name(name):
    return name


def canonical_name_wire(name):
    if name == ".":
        return b"\x00"
    out = bytearray()
    for lbl in name.rstrip(".").split("."):
        b = lbl.encode("ascii")
        out.append(len(b))
        out.extend(b)
    out.append(0)
    return bytes(out)
