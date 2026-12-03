"""DNS packet parsing (RFC 1035) and RRset canonicalization (RFC 4034).

The public entry points :func:`parse_packet` and
:func:`canonicalize_rrset` never raise on malformed wire data: they return a
structured result with ``ok: False`` and a stable ``error_code``.
:class:`~dnswire.name.DnsWireError` is still raised for schema-level misuse
of :func:`evaluate_case`.
"""
import ipaddress
import struct

from .name import (
    DnsWireError,
    canonical_name_wire,
    canonicalize_name,
    decode_name,
)

TYPE_NAMES = {
    1: "A", 2: "NS", 5: "CNAME", 6: "SOA", 12: "PTR", 15: "MX",
    16: "TXT", 28: "AAAA", 33: "SRV", 41: "OPT",
}
NAME_RTYPES = frozenset({2, 5, 12})  # NS, CNAME, PTR: one domain name

_SECTIONS = ("questions", "answers", "authorities", "additionals")


def _fail(code, header=None):
    """Build the uniform result shape for an unrecoverable wire error."""
    return {
        "ok": False,
        "error_code": code,
        "header": header,
        "questions": [],
        "answers": [],
        "authorities": [],
        "additionals": [],
    }


def _check(length_wanted, end, packet, code="truncated_section"):
    """Raise when ``end`` would read past the end of the packet."""
    if end > len(packet):
        raise DnsWireError(code, f"need {length_wanted} octets but only {len(packet) - end + length_wanted} remain")


def _format_ipv6(raw):
    return str(ipaddress.IPv6Address(raw))


# ---------------------------------------------------------------------------
# RDATA parsing. Every parser receives the whole packet so that embedded
# compression pointers resolve in full-packet context, plus the RDATA window
# and the offset at which the window begins. Parsers consume exactly
# ``len(rdata)`` octets or raise ``invalid_rdata`` / a name error.
# ---------------------------------------------------------------------------

def _parse_name_rdata(packet, rdata, off, allow_forward_pointers, forbid_compression=False):
    target, end = decode_name(
        packet, off,
        allow_forward_pointers=allow_forward_pointers,
        allow_compression=not forbid_compression,
    )
    if end != off + len(rdata):
        raise DnsWireError("invalid_rdata", "domain name does not fill RDATA exactly")
    return target


def _parse_txt(rdata):
    strings = []
    p = 0
    while p < len(rdata):
        slen = rdata[p]
        start = p + 1
        stop = start + slen
        if stop > len(rdata):
            raise DnsWireError("invalid_rdata", "TXT character-string runs past RDATA")
        strings.append(rdata[start:stop].decode("latin-1"))
        p = stop
    if not strings:
        raise DnsWireError("invalid_rdata", "TXT RDATA must contain at least one character-string")
    return {"strings": strings, "text": "".join(strings)}


def _parse_opt_rdata(rdata):
    options = []
    p = 0
    while p < len(rdata):
        if p + 4 > len(rdata):
            raise DnsWireError("invalid_opt", "OPT option header is truncated")
        code, olen = struct.unpack("!HH", rdata[p : p + 4])
        start = p + 4
        stop = start + olen
        if stop > len(rdata):
            raise DnsWireError("invalid_opt", "OPT option data length runs past RDATA")
        options.append({
            "code": code,
            "length": olen,
            "data_hex": rdata[start:stop].hex(),
        })
        p = stop
    return options


def _parse_rdata(packet, rtype, rdata, off, allow_forward_pointers):
    if rtype == 1:  # A
        if len(rdata) != 4:
            raise DnsWireError("invalid_rdata", "A RDATA must be exactly 4 octets")
        return {"address": ".".join(str(b) for b in rdata)}
    if rtype == 28:  # AAAA
        if len(rdata) != 16:
            raise DnsWireError("invalid_rdata", "AAAA RDATA must be exactly 16 octets")
        return {"address": _format_ipv6(rdata)}
    if rtype in NAME_RTYPES:  # NS / CNAME / PTR
        return {"target": _parse_name_rdata(packet, rdata, off, allow_forward_pointers)}
    if rtype == 15:  # MX
        if len(rdata) < 3:
            raise DnsWireError("invalid_rdata", "MX RDATA is too short")
        (preference,) = struct.unpack("!H", rdata[:2])
        exchange = _parse_name_rdata(packet, rdata[2:], off + 2, allow_forward_pointers)
        return {"preference": preference, "exchange": exchange}
    if rtype == 6:  # SOA
        mname, p = decode_name(packet, off, allow_forward_pointers=allow_forward_pointers)
        rname, p = decode_name(packet, p, allow_forward_pointers=allow_forward_pointers)
        if p + 20 != off + len(rdata):
            raise DnsWireError("invalid_rdata", "SOA fixed fields do not fill RDATA exactly")
        serial, refresh, retry, expire, minimum = struct.unpack("!IIIII", rdata[p - off : p - off + 20])
        return {
            "mname": mname, "rname": rname, "serial": serial,
            "refresh": refresh, "retry": retry, "expire": expire, "minimum": minimum,
        }
    if rtype == 16:  # TXT
        return _parse_txt(rdata)
    if rtype == 33:  # SRV (RFC 2782): target must not be compressed
        if len(rdata) < 6:
            raise DnsWireError("invalid_rdata", "SRV RDATA is too short")
        priority, weight, port = struct.unpack("!HHH", rdata[:6])
        target = _parse_name_rdata(
            packet, rdata[6:], off + 6, allow_forward_pointers, forbid_compression=True
        )
        return {"priority": priority, "weight": weight, "port": port, "target": target}
    if rtype == 41:  # OPT meta-RR; context checks live in the section reader
        return {"options": _parse_opt_rdata(rdata)}
    return {"raw_hex": rdata.hex()}


# ---------------------------------------------------------------------------
# Full-packet parsing
# ---------------------------------------------------------------------------

def _parse_wire(data, allow_forward_pointers=False):
    """Internal parse: returns public dicts and raises DnsWireError on wire faults."""
    if len(data) < 12:
        raise DnsWireError("truncated_header", "packet is shorter than the 12-octet DNS header")

    pid, flags, qd, an, ns, ar = struct.unpack("!HHHHHH", data[:12])
    header = {
        "id": pid,
        "qr": (flags >> 15) & 1,
        "opcode": (flags >> 11) & 0xF,
        "aa": (flags >> 10) & 1,
        "tc": (flags >> 9) & 1,
        "rd": (flags >> 8) & 1,
        "ra": (flags >> 7) & 1,
        "z": (flags >> 6) & 1,
        "ad": (flags >> 5) & 1,
        "cd": (flags >> 4) & 1,
        "rcode": flags & 0xF,
        "extended_rcode": flags & 0xF,
        "qdcount": qd,
        "ancount": an,
        "nscount": ns,
        "arcount": ar,
    }
    pos = 12

    questions = []
    for _ in range(qd):
        qname, pos = decode_name(data, pos, allow_forward_pointers=allow_forward_pointers)
        _check(4, pos + 4, data, "truncated_section")
        qtype, qclass = struct.unpack("!HH", data[pos : pos + 4])
        pos += 4
        questions.append({
            "qname": qname,
            "qtype": qtype,
            "qtype_name": TYPE_NAMES.get(qtype, f"TYPE{qtype}"),
            "qclass": qclass,
        })

    opt_seen = False

    def _read_rrs(count, section):
        nonlocal pos, opt_seen
        out = []
        for _ in range(count):
            name, pos = decode_name(data, pos, allow_forward_pointers=allow_forward_pointers)
            _check(10, pos + 10, data, "truncated_section")
            rtype, rclass, ttl, rdlen = struct.unpack("!HHIH", data[pos : pos + 10])
            pos += 10
            rstart = pos
            _check(rdlen, pos + rdlen, data, "truncated_section")
            rdata = data[rstart : rstart + rdlen]
            pos += rdlen

            if rtype == 41:
                if section != "additionals":
                    raise DnsWireError("invalid_opt", "OPT pseudo-RR is only allowed in additionals")
                if opt_seen:
                    raise DnsWireError("invalid_opt", "at most one OPT pseudo-RR is allowed")
                if name != ".":
                    raise DnsWireError("invalid_opt", "OPT owner name must be the root")
                opt_seen = True
                parsed_rdata = _parse_rdata(
                    data, rtype, rdata, rstart, allow_forward_pointers
                )
                ext_rcode = (ttl >> 24) & 0xFF
                header["extended_rcode"] = (ext_rcode << 4) | header["rcode"]
                out.append({
                    "name": name,
                    "type": rtype,
                    "type_name": "OPT",
                    "class": rclass,
                    "ttl": ttl,
                    "rdlength": rdlen,
                    "rdata": {
                        "udp_payload_size": rclass,
                        "ext_rcode": ext_rcode,
                        "edns_version": (ttl >> 16) & 0xFF,
                        "do": (ttl >> 15) & 1,
                        "z_flags": ttl & 0x7FFF,
                        "options": parsed_rdata["options"],
                    },
                    "rdata_hex": rdata.hex(),
                    "_rdata_off": rstart,
                })
                continue

            parsed_rdata = _parse_rdata(
                data, rtype, rdata, rstart, allow_forward_pointers
            )
            out.append({
                "name": name,
                "type": rtype,
                "type_name": TYPE_NAMES.get(rtype, f"TYPE{rtype}"),
                "class": rclass,
                "ttl": ttl,
                "rdlength": rdlen,
                "rdata": parsed_rdata,
                "rdata_hex": rdata.hex(),
                "_rdata_off": rstart,
            })
        return out

    answers = _read_rrs(an, "answers")
    authorities = _read_rrs(ns, "authorities")
    additionals = _read_rrs(ar, "additionals")

    if pos != len(data):
        raise DnsWireError(
            "trailing_bytes", f"{len(data) - pos} trailing octet(s) after the last section"
        )

    return {
        "ok": True,
        "error_code": None,
        "header": header,
        "questions": questions,
        "answers": answers,
        "authorities": authorities,
        "additionals": additionals,
    }


def parse_packet(data, allow_forward_pointers=False):
    """Parse a complete DNS message; always return a structured result."""
    try:
        parsed = _parse_wire(data, allow_forward_pointers=allow_forward_pointers)
    except DnsWireError as exc:
        return _fail(exc.code)
    for section in _SECTIONS[1:]:
        for rr in parsed[section]:
            rr.pop("_rdata_off", None)
    return parsed


# ---------------------------------------------------------------------------
# RFC 4034 §6 canonical RRset construction
# ---------------------------------------------------------------------------

def _canonical_rdata(packet, rr, allow_forward_pointers):
    """Rebuild RDATA with lowercased, decompressed names (RFC 4034 §6.2)."""
    rtype = rr["type"]
    off = rr["_rdata_off"]
    rdata = bytes.fromhex(rr["rdata_hex"])

    if rtype in NAME_RTYPES:  # NS / CNAME / PTR
        target, end = decode_name(packet, off, allow_forward_pointers=allow_forward_pointers)
        if end != off + len(rdata):
            raise DnsWireError("invalid_rdata", "domain name does not fill RDATA exactly")
        return canonical_name_wire(canonicalize_name(target))
    if rtype == 15:  # MX
        (preference,) = struct.unpack("!H", rdata[:2])
        exchange, end = decode_name(packet, off + 2, allow_forward_pointers=allow_forward_pointers)
        if end != off + len(rdata):
            raise DnsWireError("invalid_rdata", "exchange does not fill MX RDATA exactly")
        return struct.pack("!H", preference) + canonical_name_wire(canonicalize_name(exchange))
    if rtype == 6:  # SOA
        mname, p = decode_name(packet, off, allow_forward_pointers=allow_forward_pointers)
        rname, p = decode_name(packet, p, allow_forward_pointers=allow_forward_pointers)
        fixed = rdata[p - off :]
        if len(fixed) != 20:
            raise DnsWireError("invalid_rdata", "SOA fixed fields do not fill RDATA exactly")
        return (
            canonical_name_wire(canonicalize_name(mname))
            + canonical_name_wire(canonicalize_name(rname))
            + fixed
        )
    if rtype == 33:  # SRV: target is uncompressed on the wire, still lowercase it
        priority, weight, port = struct.unpack("!HHH", rdata[:6])
        target, end = decode_name(
            packet, off + 6,
            allow_forward_pointers=allow_forward_pointers,
            allow_compression=False,
        )
        if end != off + len(rdata):
            raise DnsWireError("invalid_rdata", "SRV target does not fill RDATA exactly")
        return (
            struct.pack("!HHH", priority, weight, port)
            + canonical_name_wire(canonicalize_name(target))
        )
    # A, AAAA, TXT and unknown types: RDATA is canonicalized as-is; in
    # particular TXT character-strings keep their original case.
    return rdata


def _name_order_key(name):
    """RFC 4034 §6.1 canonical name order: reversed lowercase label octets."""
    if name == ".":
        return ()
    labels = [canonicalize_name(l).encode("latin-1") for l in name.rstrip(".").split(".")]
    return tuple(reversed(labels))


def canonicalize_rrset(data, section="answers", allow_forward_pointers=False):
    if section not in _SECTIONS[1:]:
        raise DnsWireError("invalid_section", f"unknown section: {section!r}")
    try:
        parsed = _parse_wire(data, allow_forward_pointers=allow_forward_pointers)

        # OPT is a meta-RR (RFC 6891), never part of an RRset.
        records = [rr for rr in parsed[section] if rr["type"] != 41]

        groups = {}
        for rr in records:
            owner = canonicalize_name(rr["name"])
            groups.setdefault((owner, rr["class"], rr["type"]), []).append(rr)

        rrsets = []
        for (owner, rclass, rtype), rrs in sorted(
            groups.items(),
            key=lambda item: (_name_order_key(item[0][0]), item[0][1], item[0][2]),
        ):
            canonical_records = []
            for rr in rrs:
                wire = _canonical_rdata(data, rr, allow_forward_pointers)
                if wire not in canonical_records:  # RFC 2181 §5.2 dedup
                    canonical_records.append(wire)
            canonical_records.sort()  # unsigned big-endian octet order
            rrsets.append({
                "owner": owner,
                "class": rclass,
                "type": rtype,
                "type_name": TYPE_NAMES.get(rtype, f"TYPE{rtype}"),
                "min_ttl": min(rr["ttl"] for rr in rrs),
                "raw_count": len(rrs),
                "deduped_count": len(canonical_records),
                "records": [{"canonical_rdata_hex": w.hex()} for w in canonical_records],
            })
    except DnsWireError as exc:
        return {"ok": False, "error_code": exc.code, "section": section, "rrsets": []}

    return {"ok": True, "error_code": None, "section": section, "rrsets": rrsets}


# ---------------------------------------------------------------------------
# JSON fixture driver
# ---------------------------------------------------------------------------

def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise DnsWireError("invalid_case", "case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict):
                raise DnsWireError("invalid_operation", "each operation must be an object")
            kind = op.get("op")
            hex_text = op.get("hex")
            if not isinstance(hex_text, str):
                raise DnsWireError("invalid_hex", "operation hex must be a string")
            cleaned = "".join(hex_text.split())
            if len(cleaned) % 2 or any(c not in "0123456789abcdefABCDEF" for c in cleaned):
                raise DnsWireError("invalid_hex", "hex must be even-length ASCII hexadecimal")
            raw = bytes.fromhex(cleaned)
            fwd = op.get("allow_forward_pointers", False)
            if not isinstance(fwd, bool):
                raise DnsWireError("invalid_allow_forward_pointers", "allow_forward_pointers must be a bool")
            if kind == "parse_packet":
                results.append(parse_packet(raw, allow_forward_pointers=fwd))
            elif kind == "canonicalize_rrset":
                target = op.get("section", "answers")
                if target not in _SECTIONS[1:]:
                    raise DnsWireError("invalid_section", f"section must be one of {_SECTIONS[1:]}")
                results.append(
                    canonicalize_rrset(raw, section=target, allow_forward_pointers=fwd)
                )
            else:
                raise DnsWireError("unsupported_op", f"unsupported op: {kind!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except DnsWireError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
