"""Minimal baseline vCard parser."""


def parse_vcards(text):
    cards = []
    cur = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.upper() == "BEGIN:VCARD":
            cur = {"version": None, "fn": "", "properties": []}
            continue
        if line.upper() == "END:VCARD":
            if cur is not None:
                cards.append(cur)
                cur = None
            continue
        if cur is None or ":" not in line:
            continue
        left, val = line.split(":", 1)
        parts = left.split(";")
        name = parts[0].upper()
        params = {}
        for p in parts[1:]:
            if "=" in p:
                pk, pv = p.split("=", 1)
                params[pk.upper()] = [pv.strip('"')]
        if name == "VERSION":
            cur["version"] = val
        else:
            if name == "FN" and not cur["fn"]:
                cur["fn"] = val
            cur["properties"].append({"group": None, "name": name, "params": params, "pref": None, "value": val})
    return {"op": "parse", "ok": True, "error_code": None, "cards": cards}


def canonicalize_vcards(text):
    parsed = parse_vcards(text)
    if not parsed["ok"]:
        return {"op": "canonicalize", "ok": False, "error_code": parsed["error_code"], "text": None, "card_count": 0}
    lines = []
    for c in parsed["cards"]:
        lines.append("BEGIN:VCARD")
        lines.append("VERSION:4.0")
        for p in c["properties"]:
            lines.append(f"{p['name']}:{p['value']}")
        lines.append("END:VCARD")
    return {"op": "canonicalize", "ok": True, "error_code": None, "text": "\r\n".join(lines) + ("\r\n" if lines else ""), "card_count": len(parsed["cards"])}


def run_operations(operations):
    out = []
    for item in operations:
        op = item["op"]
        if op == "parse":
            out.append(parse_vcards(item["text"]))
        elif op == "canonicalize":
            out.append(canonicalize_vcards(item["text"]))
        else:
            raise ValueError(f"unsupported op: {op}")
    return out
