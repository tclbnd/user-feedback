"""Deterministic name-based UUID derivation and monotonic batch checks.

Implements RFC 9562 name-based derivation (v3 = MD5, v5 = SHA-1) with the
four standard namespaces plus arbitrary UUID namespaces, and strict /
non-strict big-endian monotonic verification and sorting for v6/v7 batches.
"""
import hashlib

from .codec import (
    UuidError,
    canonical_hex,
    inspect_uuid,
    parse_uuid,
    v1_to_v6,
    v6_to_v1,
)

NAMESPACES = {
    "dns": "6ba7b810-9dad-11d1-80b4-00c04fd430c8",
    "url": "6ba7b811-9dad-11d1-80b4-00c04fd430c8",
    "oid": "6ba7b812-9dad-11d1-80b4-00c04fd430c8",
    "x500": "6ba7b814-9dad-11d1-80b4-00c04fd430c8",
}

_DERIVE_VERSIONS = (3, 5)
_BATCH_VERSIONS = (6, 7)


def _resolve_namespace(namespace):
    """Resolve a namespace alias or UUID string to ``(canonical, raw16)``."""
    if not isinstance(namespace, str):
        raise UuidError("namespace must be a string")
    alias = NAMESPACES.get(namespace.lower())
    if alias is not None:
        raw, _fmt = parse_uuid(alias)
        return alias, raw
    raw, _fmt = parse_uuid(namespace)
    if raw is None:
        raise UuidError(f"invalid namespace: {namespace!r}")
    return canonical_hex(raw), raw


def derive_named_uuid(version, namespace, name):
    """Derive a deterministic v3 (MD5) or v5 (SHA-1) UUID.

    The digest is computed over ``namespace_bytes + name.encode("utf-8")``;
    the version nibble and RFC 9562 variant bits are then set.  ``namespace``
    is one of ``DNS``/``URL``/``OID``/``X500`` (case-insensitive) or any
    strict UUID string.
    """
    if isinstance(version, bool) or not isinstance(version, int):
        raise UuidError("derive version must be integer 3 or 5")
    if version not in _DERIVE_VERSIONS:
        raise UuidError("derive version must be 3 (MD5) or 5 (SHA-1)")
    if not isinstance(name, str):
        raise UuidError("derive name must be a string")

    namespace_canonical, namespace_raw = _resolve_namespace(namespace)
    payload = namespace_raw + name.encode("utf-8")
    if version == 3:
        digest = hashlib.md5(payload).digest()
    else:
        digest = hashlib.sha1(payload).digest()[:16]

    derived = bytearray(digest)
    derived[6] = (derived[6] & 0x0F) | (version << 4)
    derived[8] = (derived[8] & 0x3F) | 0x80

    hx = bytes(derived).hex()
    return {
        "version": version,
        "namespace_canonical": namespace_canonical,
        "canonical": canonical_hex(bytes(derived)),
        "hex": hx,
    }


def _batch_failure(reason, bad_index):
    return {
        "ok": False,
        "reason": reason,
        "bad_index": bad_index,
        "is_monotonic": False,
        "violations": [],
        "sorted_canonical": [],
        "span_ms": None,
    }


def check_monotonic_batch(values, version, strict=True):
    """Verify a v6/v7 batch is monotonic in 16-byte big-endian order.

    Every element must parse as a strict UUID, use the ``rfc9562`` variant
    and carry the declared ``version``; otherwise an ``ok: False`` result with
    ``reason`` (``"invalid_syntax"`` / ``"version_mismatch"``) and the first
    ``bad_index`` is returned.

    In ``strict=True`` mode consecutive elements must satisfy ``prev < curr``
    (equality is a ``"duplicate"`` violation, a decrease is
    ``"out_of_order"``); in ``strict=False`` equality is allowed and only
    decreases are reported.  ``sorted_canonical`` is ascending by raw
    big-endian bytes and ``span_ms`` is ``max_ms - min_ms`` from the decoded
    time fields (``None`` for an empty batch).
    """
    if isinstance(version, bool) or not isinstance(version, int):
        raise UuidError("check_batch version must be integer 6 or 7")
    if version not in _BATCH_VERSIONS:
        raise UuidError("check_batch version must be 6 (v6) or 7 (v7)")
    if not isinstance(strict, bool):
        raise UuidError("check_batch strict must be a boolean")
    if not isinstance(values, list):
        raise UuidError("check_batch values must be a list of UUID strings")

    entries = []
    for index, value in enumerate(values):
        if not isinstance(value, str):
            return _batch_failure("invalid_syntax", index)
        info = inspect_uuid(value)
        if not info["ok"]:
            return _batch_failure("invalid_syntax", index)
        if (
            info["special"] is not None
            or info["variant"] != "rfc9562"
            or info["version"] != version
        ):
            return _batch_failure("version_mismatch", index)
        entries.append((info, bytes.fromhex(info["hex"])))

    canons = [info["canonical"] for info, _raw in entries]
    raws = [raw for _info, raw in entries]

    violations = []
    is_monotonic = True
    for i in range(len(entries) - 1):
        prev_canon, curr_canon = canons[i], canons[i + 1]
        if raws[i] == raws[i + 1]:
            if strict:
                is_monotonic = False
                violations.append({
                    "index": i + 1,
                    "kind": "duplicate",
                    "prev": prev_canon,
                    "curr": curr_canon,
                })
        elif raws[i] > raws[i + 1]:
            is_monotonic = False
            violations.append({
                "index": i + 1,
                "kind": "out_of_order",
                "prev": prev_canon,
                "curr": curr_canon,
            })

    ms_list = []
    for info, _raw in entries:
        fields = info["fields"]
        if version == 7:
            ms_list.append(fields["unix_ts_ms"])
        else:
            ms_list.append(fields["unix_ms"])
    span_ms = (max(ms_list) - min(ms_list)) if ms_list else None

    sorted_canonical = sorted(
        canons,
        key=lambda canon: bytes.fromhex(canon.replace("-", "")),
    )

    return {
        "ok": True,
        "reason": None,
        "bad_index": None,
        "is_monotonic": is_monotonic,
        "violations": violations,
        "sorted_canonical": sorted_canonical,
        "span_ms": span_ms,
    }


def _require_str(op, key):
    value = op.get(key)
    if not isinstance(value, str):
        raise UuidError(f"operation {op.get('op')!r}: {key} must be a string")
    return value


def evaluate_case(case, default_name="case"):
    name = default_name
    if isinstance(case, dict) and isinstance(case.get("name"), str):
        name = case["name"]
    try:
        if not isinstance(case, dict):
            raise UuidError("case must be an object with an operations list")
        operations = case.get("operations")
        if not isinstance(operations, list):
            raise UuidError("case must be an object with an operations list")

        results = []
        for op in operations:
            if not isinstance(op, dict):
                raise UuidError("each operation must be an object")
            kind = op.get("op")

            if kind == "inspect":
                value = _require_str(op, "value")
                results.append({"op": "inspect", **inspect_uuid(value)})

            elif kind == "convert":
                value = _require_str(op, "value")
                direction = op.get("direction")
                if direction == "v1_to_v6":
                    result = v1_to_v6(value)
                elif direction == "v6_to_v1":
                    result = v6_to_v1(value)
                else:
                    raise UuidError(
                        "convert.direction must be 'v1_to_v6' or 'v6_to_v1'"
                    )
                results.append({"op": "convert", **result})

            elif kind == "derive":
                version = op.get("version")
                if isinstance(version, bool) or not isinstance(version, int):
                    raise UuidError("derive.version must be integer 3 or 5")
                if version not in _DERIVE_VERSIONS:
                    raise UuidError("derive.version must be 3 or 5")
                namespace = _require_str(op, "namespace")
                name_value = _require_str(op, "name")
                results.append({
                    "op": "derive",
                    **derive_named_uuid(version, namespace, name_value),
                })

            elif kind == "check_batch":
                version = op.get("version")
                if isinstance(version, bool) or not isinstance(version, int):
                    raise UuidError("check_batch.version must be integer 6 or 7")
                if version not in _BATCH_VERSIONS:
                    raise UuidError("check_batch.version must be 6 or 7")
                values = op.get("values")
                if not isinstance(values, list) or not all(
                    isinstance(item, str) for item in values
                ):
                    raise UuidError("check_batch.values must be a list of strings")
                strict = op.get("strict", True)
                if not isinstance(strict, bool):
                    raise UuidError("check_batch.strict must be a boolean")
                results.append({
                    "op": "check_batch",
                    **check_monotonic_batch(values, version, strict=strict),
                })

            else:
                raise UuidError(f"unsupported op: {kind!r}")

        return {"name": name, "valid": True, "error": None, "results": results}
    except UuidError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
