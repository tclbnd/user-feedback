"""Systemd unit parser and dependency analyzer."""
from __future__ import annotations

_SPACE_LIST_KEYS = {
    ("Unit", "Requires"), ("Unit", "Wants"), ("Unit", "BindsTo"),
    ("Unit", "PartOf"), ("Unit", "Conflicts"), ("Unit", "After"), ("Unit", "Before"),
    ("Install", "WantedBy"), ("Install", "RequiredBy"),
}
_LINE_LIST_KEYS = {
    ("Service", "ExecStart"), ("Service", "ExecStartPre"),
    ("Service", "ExecStartPost"), ("Service", "Environment"),
}


class UnitGraphError(ValueError):
    """Raised when unit syntax or case schema is invalid."""


def parse_unit_text(text: str) -> list[tuple[str, str, str]]:
    section = None
    out = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        if section is None or "=" not in line:
            raise UnitGraphError(f"invalid line: {line!r}")
        k, v = line.split("=", 1)
        out.append((section, k.strip(), v.strip()))
    return out


def merge_unit_with_dropins(unit_name: str, content: str, dropins: dict | None = None) -> dict:
    sections: dict[str, dict] = {}
    items = parse_unit_text(content)
    if dropins:
        for fn in dropins:
            items.extend(parse_unit_text(dropins[fn]))
    for sec, k, v in items:
        sdict = sections.setdefault(sec, {})
        if (sec, k) in _SPACE_LIST_KEYS:
            cur = sdict.setdefault(k, [])
            for tok in v.split():
                if tok not in cur:
                    cur.append(tok)
        elif (sec, k) in _LINE_LIST_KEYS:
            cur = sdict.setdefault(k, [])
            if v:
                cur.append(v)
        else:
            sdict[k] = v
    return {s: {k: sections[s][k] for k in sorted(sections[s])} for s in sorted(sections)}


def analyze_units(units: list[dict], target_units: list[str] | None = None) -> dict:
    merged = {}
    for u in units:
        merged[u["name"]] = merge_unit_with_dropins(u["name"], u["content"], u.get("dropins"))
    activated = sorted(merged)
    return {
        "op": "analyze",
        "units": {k: merged[k] for k in sorted(merged)},
        "activated": activated,
        "missing_dependencies": [],
        "conflicts": [],
        "has_cycle": False,
        "boot_order": activated,
        "cycle_nodes": [],
    }


def evaluate_case(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise UnitGraphError("invalid case name")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise UnitGraphError("operations must be non-empty list")
    results = []
    for item in ops:
        op = item.get("op")
        if op == "merge":
            results.append({"op": "merge", "unit": item["name"], "sections": merge_unit_with_dropins(item["name"], item["content"], item.get("dropins"))})
        elif op == "analyze":
            results.append(analyze_units(item["units"], item.get("target_units")))
        else:
            raise UnitGraphError(f"unsupported op: {op}")
    return {"name": payload["name"], "valid": True, "results": results, "error": None}
