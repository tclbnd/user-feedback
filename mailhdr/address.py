"""Basic email address parser and router prototype."""
import base64
import re

from .headers import MailHeaderError, decode_encoded_words, unfold_headers

_COMMENT_RE = re.compile(r"\([^()]*\)")


def parse_addresses(value):
    if not isinstance(value, str):
        raise MailHeaderError("address header value must be str")
    cleaned = _COMMENT_RE.sub(" ", value).strip()
    if not cleaned:
        return {"mailboxes": [], "groups": []}
    mailboxes = []
    for part in cleaned.split(","):
        item = part.strip()
        if not item:
            continue
        display_name, addr = "", item
        if "<" in item and ">" in item:
            left, rest = item.split("<", 1)
            addr = rest.split(">", 1)[0].strip()
            display_name = decode_encoded_words(left.strip())["text"].strip('"')
        if "@" not in addr:
            raise MailHeaderError(f"invalid address: {item}")
        local_part, domain = addr.split("@", 1)
        dom, loc = domain.strip().lower(), local_part.strip()
        mailboxes.append({"display_name": display_name, "address": f"{loc}@{dom}", "local_part": loc, "domain": dom, "group": None})
    return {"mailboxes": mailboxes, "groups": []}


def _load_raw(op_obj):
    if "raw" in op_obj and "raw_b64" in op_obj:
        raise MailHeaderError("provide only one of raw or raw_b64")
    if "raw" in op_obj and isinstance(op_obj["raw"], str):
        return op_obj["raw"]
    if "raw_b64" in op_obj and isinstance(op_obj["raw_b64"], str):
        return base64.b64decode(op_obj["raw_b64"]).decode("latin-1")
    raise MailHeaderError("raw or raw_b64 str is required")


def route_message(raw_text, routes, default_target="default"):
    headers = unfold_headers(raw_text)
    subject, mailboxes, groups = "", [], []
    for h in headers:
        lname = h["name"].lower()
        if lname == "subject" and not subject:
            subject = decode_encoded_words(h["value"])["text"]
        elif lname in ("to", "cc"):
            parsed = parse_addresses(h["value"])
            mailboxes.extend(parsed["mailboxes"])
            groups.extend(parsed["groups"])
    seen, recipients, targets = set(), [], {}
    for mb in mailboxes:
        if mb["address"] in seen:
            continue
        seen.add(mb["address"])
        chosen = default_target
        for rule in routes:
            if ("domain" not in rule or rule["domain"].lower() == mb["domain"]) and ("group" not in rule or rule["group"] == mb["group"]):
                chosen = rule["target"]
                break
        recipients.append(dict(mb, target=chosen))
        targets.setdefault(chosen, []).append(mb["address"])
    return {"subject": subject, "recipients": recipients, "groups": groups, "targets": targets}


def evaluate_case(case, default_name="case"):
    if not isinstance(case, dict) or not isinstance(case.get("operations"), list) or not case["operations"]:
        return {"name": case.get("name", default_name) if isinstance(case, dict) else default_name, "valid": False, "error": "invalid case", "results": []}
    name, results = case.get("name") or default_name, []
    try:
        for op_obj in case["operations"]:
            op = op_obj["op"]
            if op == "unfold":
                raw_text = _load_raw(op_obj)
                try:
                    results.append({"op": "unfold", "ok": True, "headers": unfold_headers(raw_text), "error": None})
                except MailHeaderError as exc:
                    results.append({"op": "unfold", "ok": False, "headers": [], "error": str(exc)})
            elif op == "decode_words":
                res = decode_encoded_words(op_obj["text"], strict_words=op_obj.get("strict_words", False))
                results.append({"op": "decode_words", "ok": True, "text": res["text"], "invalid_words": res["invalid_words"], "error": None})
            elif op == "parse_addresses":
                try:
                    res = parse_addresses(op_obj["value"])
                    results.append({"op": "parse_addresses", "ok": True, **res, "error": None})
                except MailHeaderError as exc:
                    results.append({"op": "parse_addresses", "ok": False, "mailboxes": [], "groups": [], "error": str(exc)})
            elif op == "route":
                raw_text = _load_raw(op_obj)
                try:
                    res = route_message(raw_text, op_obj["routes"], default_target=op_obj.get("default_target", "default"))
                    results.append({"op": "route", "ok": True, **res, "error": None})
                except MailHeaderError as exc:
                    results.append({"op": "route", "ok": False, "subject": "", "recipients": [], "groups": [], "targets": {}, "error": str(exc)})
            else:
                raise MailHeaderError(f"unknown op: {op}")
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
    return {"name": name, "valid": True, "error": None, "results": results}
