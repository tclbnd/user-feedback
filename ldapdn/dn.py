"""Starter naive ldapdn implementation."""
from __future__ import annotations


class LdapDnError(ValueError):
    """Raised on invalid LDAP DN or operation payload."""


def parse_dn(dn_str: str) -> list[list[dict]]:
    if not isinstance(dn_str, str):
        raise LdapDnError("dn must be string")
    if dn_str == "":
        return []
    rdns = []
    for part in dn_str.split(","):
        if "=" not in part:
            raise LdapDnError(f"missing '=' in {part!r}")
        k, v = part.split("=", 1)
        rdns.append([{"type": k.strip().lower(), "raw_type": k.strip(), "value": v, "is_hex": v.startswith("#")}])
    return rdns


def canonicalize_dn(dn_str: str) -> str:
    rdns = parse_dn(dn_str)
    return ",".join("+".join(f"{a['type']}={a['value']}" for a in rdn) for rdn in rdns)


def dn_equals(left: str, right: str) -> bool:
    return canonicalize_dn(left).lower() == canonicalize_dn(right).lower()


def is_ancestor(ancestor: str, target: str, strict: bool = False) -> bool:
    a = parse_dn(ancestor)
    t = parse_dn(target)
    if strict and len(a) >= len(t):
        return False
    if len(a) > len(t):
        return False
    return canonicalize_dn(target).lower().endswith(canonicalize_dn(ancestor).lower())


def evaluate_case(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise LdapDnError("invalid case name")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise LdapDnError("operations must be non-empty list")
    results = []
    for item in ops:
        op = item.get("op")
        if op == "parse":
            results.append({"op": "parse", "rdns": parse_dn(item["dn"]), "canonical": canonicalize_dn(item["dn"])})
        elif op == "canonicalize":
            results.append({"op": "canonicalize", "canonical": canonicalize_dn(item["dn"])})
        elif op == "equals":
            results.append({"op": "equals", "equal": dn_equals(item["left"], item["right"])})
        elif op == "is_ancestor":
            results.append({"op": "is_ancestor", "is_ancestor": is_ancestor(item["ancestor"], item["target"], item.get("strict", False))})
        else:
            raise LdapDnError(f"unsupported op: {op}")
    return {"name": payload["name"], "valid": True, "results": results, "error": None}
