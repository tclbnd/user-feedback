"""Basic UUID namespace derivation and batch sorting prototype."""
import hashlib
from .codec import UuidError, inspect_uuid, parse_uuid, v1_to_v6, v6_to_v1

NAMESPACES = {
    "dns": "6ba7b810-9dad-11d1-80b4-00c04fd430c8",
    "url": "6ba7b811-9dad-11d1-80b4-00c04fd430c8",
    "oid": "6ba7b812-9dad-11d1-80b4-00c04fd430c8",
    "x500": "6ba7b814-9dad-11d1-80b4-00c04fd430c8",
}


def derive_named_uuid(version, namespace, name):
    ns_canon = NAMESPACES.get(str(namespace).lower(), str(namespace).lower())
    ns_raw, _ = parse_uuid(ns_canon)
    if ns_raw is None:
        raise UuidError("invalid namespace")
    digest = hashlib.sha1(ns_raw + str(name).encode("utf-8")).digest()[:16]
    hx = digest.hex()
    canon = f"{hx[0:8]}-{hx[8:12]}-{hx[12:16]}-{hx[16:20]}-{hx[20:32]}"
    return {"version": version, "namespace_canonical": ns_canon, "canonical": canon, "hex": hx}


def check_monotonic_batch(values, version, strict=True):
    parsed = [inspect_uuid(v) for v in values]
    canons = [p["canonical"] for p in parsed]
    raws = [bytes.fromhex(p["hex"]) for p in parsed]
    violations = []
    for i in range(len(canons) - 1):
        if canons[i] > canons[i + 1]:
            violations.append({"index": i + 1, "kind": "out_of_order", "prev": canons[i], "curr": canons[i + 1]})
    ms_list = [int.from_bytes(r[0:6], "big") for r in raws] if raws else []
    span = (max(ms_list) - min(ms_list)) if ms_list else None
    return {
        "ok": True,
        "reason": None,
        "bad_index": None,
        "is_monotonic": len(violations) == 0,
        "violations": violations,
        "sorted_canonical": sorted(canons),
        "span_ms": span,
    }


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise UuidError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            kind = op.get("op")
            if kind == "inspect":
                results.append({"op": "inspect", **inspect_uuid(op.get("value"))})
            elif kind == "convert":
                fn = v1_to_v6 if op.get("direction") == "v1_to_v6" else v6_to_v1
                results.append({"op": "convert", **fn(op.get("value"))})
            elif kind == "derive":
                results.append({"op": "derive", **derive_named_uuid(op.get("version"), op.get("namespace"), op.get("name"))})
            elif kind == "check_batch":
                results.append({"op": "check_batch", **check_monotonic_batch(op.get("values", []), op.get("version"), strict=op.get("strict", True))})
            else:
                raise UuidError(f"unsupported op: {kind!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except UuidError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
