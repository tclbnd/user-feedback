"""Minimal baseline recursive-descent CFG matcher."""


def _match_charset(spec, ch):
    if "-" in spec and len(spec) == 3:
        return spec[0] <= ch <= spec[2]
    return ch in spec


def audit_grammar(start, rules):
    issues = []
    if start not in rules:
        issues.append({"code": "UNDEFINED_START", "symbol": start})
    for nt, prods in rules.items():
        for prod in prods:
            for sym in prod:
                if "nt" in sym and sym["nt"] not in rules:
                    issues.append({"code": "UNDEFINED_NONTERMINAL", "symbol": sym["nt"]})
    uniq = sorted({(x["code"], x["symbol"]) for x in issues})
    res = [{"code": c, "symbol": s} for c, s in uniq]
    return {"op": "audit_grammar", "ok": len(res) == 0, "nullable": [], "issue_count": len(res), "issues": res}


def _match_prefix(start, rules, text, depth=0):
    if depth > 10:
        return False, False
    best_pref = False
    best_comp = False

    def rec(sym_list, pos, d):
        nonlocal best_pref, best_comp
        if d > 10:
            return
        if pos == len(text):
            best_pref = True
            if not sym_list:
                best_comp = True
                return
        if not sym_list:
            return
        head, tail = sym_list[0], sym_list[1:]
        if "lit" in head:
            lit = head["lit"]
            rem = text[pos:]
            if rem.startswith(lit):
                rec(tail, pos + len(lit), d + 1)
            elif lit.startswith(rem):
                best_pref = True
        elif "charset" in head:
            if pos < len(text) and _match_charset(head["charset"], text[pos]):
                rec(tail, pos + 1, d + 1)
        elif "nt" in head:
            for prod in rules.get(head["nt"], []):
                rec(prod + tail, pos, d + 1)

    rec([{"nt": start}], 0, depth)
    return best_pref, best_comp


def compute_token_mask(start, rules, prefix, vocab):
    pv, pc = _match_prefix(start, rules, prefix)
    allowed = []
    blocked = []
    for tok in sorted(vocab, key=lambda x: x["id"]):
        if tok.get("is_eos"):
            ok = pc
        else:
            ok, _ = _match_prefix(start, rules, prefix + tok["text"])
        if ok:
            allowed.append(tok["id"])
        else:
            blocked.append(tok["id"])
    return {
        "op": "mask",
        "prefix_valid": pv,
        "prefix_complete": pc,
        "allowed_ids": allowed,
        "blocked_ids": blocked,
    }


def run_operations(operations):
    out = []
    for item in operations:
        op = item["op"]
        if op == "audit_grammar":
            out.append(audit_grammar(item["start"], item["rules"]))
        elif op == "mask":
            out.append(compute_token_mask(item["start"], item["rules"], item["prefix"], item["vocab"]))
        else:
            raise ValueError(f"unsupported op: {op}")
    return out
