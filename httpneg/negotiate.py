"""Basic HTTP content negotiation prototype (incomplete RFC 9110 §12)."""


class NegotiationError(ValueError):
    """Raised on invalid input cases, headers, variants, or resources."""


def _get_header(headers, name):
    t = name.lower()
    for k, v in headers.items():
        if k.lower() == t:
            return ", ".join(v) if isinstance(v, list) else v
    return None


def parse_qvalue(text):
    try:
        return float(text)
    except Exception:
        return None


def _split_q(header, key, fallback):
    if not header or not header.strip():
        return [{key: fallback, "q": 1.0}]
    out = []
    for raw in header.split(","):
        parts = [p.strip() for p in raw.split(";") if p.strip()]
        if not parts:
            continue
        q = 1.0
        for p in parts[1:]:
            if p.lower().startswith("q=") and (val := parse_qvalue(p[2:].strip())) is not None:
                q = val
        out.append({key: parts[0].lower(), "q": q})
    return out


def parse_accept(header):
    return [{"type": m.split("/", 1)[0], "subtype": m.split("/", 1)[1], "params": {}, "q": it["q"]}
            for it in _split_q(header, "media", "*/*") if "/" in (m := it["media"])]


def parse_accept_encoding(header):
    return _split_q(header, "coding", "*")


def parse_accept_language(header):
    return _split_q(header, "tag", "*")


def negotiate_representation(headers, variants):
    if not isinstance(headers, dict) or not isinstance(variants, list) or not variants:
        raise NegotiationError("headers dict and non-empty variants list are required")
    acc_h, enc_h, lang_h = _get_header(headers, "Accept"), _get_header(headers, "Accept-Encoding"), _get_header(headers, "Accept-Language")
    acc, enc, lang = parse_accept(acc_h), parse_accept_encoding(enc_h), parse_accept_language(lang_h)
    vary = [h for h, v in (("Accept", acc_h), ("Accept-Encoding", enc_h), ("Accept-Language", lang_h)) if v is not None]
    best = None
    for idx, var in enumerate(variants):
        ct = var["content_type"].strip()
        vt, vs = ct.split(";", 1)[0].strip().lower().split("/", 1)
        ve, vl = (var.get("encoding") or "identity").lower(), var.get("language")
        qa = max((a["q"] for a in acc if a["type"] in ("*", vt) and a["subtype"] in ("*", vs)), default=0.0)
        qe = max((e["q"] for e in enc if e["coding"] in ("*", ve)), default=0.0)
        ql = max((l["q"] for l in lang if l["tag"] == "*" or (vl and vl.lower().startswith(l["tag"]))), default=0.0)
        if qa > 0 and qe > 0 and ql > 0:
            comb = round(qa * qe * ql, 9)
            cand = ((comb, qa, qe, ql, -idx), var["id"], ct, ve, vl, qa, qe, ql, comb)
            if best is None or cand[0] > best[0]:
                best = cand
    if best is None:
        return {"status": 406, "selected": None, "content_type": None, "encoding": None, "language": None, "quality": None, "vary": vary}
    _, vid, ct, ve, vl, qa, qe, ql, comb = best
    return {"status": 200, "selected": vid, "content_type": ct, "encoding": ve, "language": vl,
            "quality": {"accept": round(qa, 3), "encoding": round(qe, 3), "language": round(ql, 3), "combined": comb}, "vary": vary}
