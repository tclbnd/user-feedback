"""Basic single-attribute LDAP equality filter implementation."""
import re

_SIMPLE_EQ = re.compile(r"^\(([A-Za-z][A-Za-z0-9-]*)=([^()*\\]*)\)$")


class LdapFilterError(ValueError):
    """Raised when a filter expression cannot be parsed."""


def parse_filter(text):
    if not isinstance(text, str):
        raise LdapFilterError("Filter must be a string")
    m = _SIMPLE_EQ.match(text)
    if not m:
        raise LdapFilterError(f"Unsupported filter syntax: {text!r}")
    return {"op": "eq", "attr": m.group(1), "value": m.group(2).encode("utf-8")}


def format_filter(node):
    if node.get("op") != "eq":
        raise LdapFilterError("Only equality filter formatting is implemented")
    return f"({node['attr']}={node['value'].decode('utf-8')})"


def encode_ber(node):
    if node.get("op") != "eq":
        raise LdapFilterError("Only equality BER encoding is implemented")
    a = node["attr"].encode("utf-8")
    v = node["value"]
    body = bytes([0x04, len(a)]) + a + bytes([0x04, len(v)]) + v
    return bytes([0xA3, len(body)]) + body


def decode_ber(data):
    if not isinstance(data, (bytes, bytearray)) or len(data) < 6 or data[0] != 0xA3:
        raise LdapFilterError("Unsupported BER filter")
    pos = 2
    if data[pos] != 0x04:
        raise LdapFilterError("Expected attribute OCTET STRING")
    la = data[pos + 1]
    attr = bytes(data[pos + 2 : pos + 2 + la]).decode("utf-8")
    pos += 2 + la
    if data[pos] != 0x04:
        raise LdapFilterError("Expected value OCTET STRING")
    lv = data[pos + 1]
    val = bytes(data[pos + 2 : pos + 2 + lv])
    return {"op": "eq", "attr": attr, "value": val}


def evaluate_filter(node, entry, schema=None):
    if node.get("op") != "eq":
        raise LdapFilterError("Only equality evaluation is implemented")
    target = node["value"].decode("utf-8").lower()
    attr_l = node["attr"].lower()
    for k, vals in entry.get("attrs", {}).items():
        if k.lower() == attr_l:
            seq = vals if isinstance(vals, list) else [vals]
            if any(str(v).lower() == target for v in seq):
                return "TRUE"
    return "FALSE"


def evaluate_case(case):
    name = str(case.get("name", "case"))
    try:
        node = parse_filter(case["filter"])
        ber = encode_ber(node)
        rt = decode_ber(ber)
        evals = {e["dn"]: evaluate_filter(rt, e, case.get("schema")) for e in case.get("entries", [])}
        return {
            "name": name,
            "valid": True,
            "error": None,
            "ber_hex": ber.hex(),
            "roundtrip_filter": format_filter(rt),
            "evaluations": evals,
            "matched_dns": [dn for dn, res in evals.items() if res == "TRUE"],
        }
    except Exception as exc:
        return {
            "name": name,
            "valid": False,
            "error": str(exc),
            "ber_hex": None,
            "roundtrip_filter": None,
            "evaluations": {},
            "matched_dns": [],
        }
