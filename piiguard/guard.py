"""Baseline PII detector and redactor."""

import re

ALL_TYPES = ("CN_ID", "BANK_CARD", "EMAIL", "CN_PHONE", "IPV4")

_PATTERNS = {
    "CN_ID": re.compile(r"\d{17}[\dXx]"),
    "BANK_CARD": re.compile(r"\d{13,19}"),
    "EMAIL": re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}"),
    "CN_PHONE": re.compile(r"1[3-9]\d{9}"),
    "IPV4": re.compile(r"\d{1,3}(?:\.\d{1,3}){3}"),
}


def detect_pii(text, types=None):
    enabled = set(ALL_TYPES) if types is None else set(types)
    entities = []
    used = []
    for etype in ALL_TYPES:
        if etype not in enabled:
            continue
        for m in _PATTERNS[etype].finditer(text):
            s, e = m.start(), m.end()
            if any(not (e <= us or s >= ue) for us, ue in used):
                continue
            used.append((s, e))
            entities.append({"type": etype, "value": m.group(0), "start": s, "end": e})
    entities.sort(key=lambda x: x["start"])
    return {"op": "detect", "count": len(entities), "entities": entities}


def redact_pii(text, mode="token", types=None):
    det = detect_pii(text, types=types)
    entities = det["entities"]
    if mode == "mask":
        out = text
        for ent in reversed(entities):
            out = out[: ent["start"]] + "***" + out[ent["end"] :]
        return {"op": "redact", "text": out, "vault": {}, "entities": entities}

    vault = {}
    val_to_tok = {}
    counters = {}
    pieces = []
    last = 0
    for ent in entities:
        key = (ent["type"], ent["value"])
        if key not in val_to_tok:
            idx = counters.get(ent["type"], 0) + 1
            counters[ent["type"]] = idx
            tok = f"<<PII:{ent['type']}:{idx}>>"
            val_to_tok[key] = tok
            vault[tok] = ent["value"]
        pieces.append(text[last : ent["start"]])
        pieces.append(val_to_tok[key])
        last = ent["end"]
    pieces.append(text[last:])
    return {"op": "redact", "text": "".join(pieces), "vault": vault, "entities": entities}


def restore_pii(text, vault):
    out = text
    count = 0
    for tok, orig in vault.items():
        if tok in out:
            count += out.count(tok)
            out = out.replace(tok, orig)
    return {"op": "restore", "text": out, "restored_count": count}


def run_operations(operations):
    results = []
    for item in operations:
        op = item["op"]
        if op == "detect":
            results.append(detect_pii(item["text"], item.get("types")))
        elif op == "redact":
            results.append(redact_pii(item["text"], item.get("mode", "token"), item.get("types")))
        elif op == "restore":
            results.append(restore_pii(item["text"], item["vault"]))
        else:
            raise ValueError(f"unsupported op: {op}")
    return results
