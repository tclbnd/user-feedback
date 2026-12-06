"""Baseline DKIM canonicalizer supporting simple single-header messages."""

import base64
import hashlib


def parse_tag_list(value):
    tags = {}
    for seg in value.split(";"):
        seg = seg.strip()
        if not seg:
            continue
        if "=" not in seg:
            return {"op": "parse_tag_list", "ok": False, "error_code": "SYNTAX_ERROR", "tags": None}
        k, v = seg.split("=", 1)
        tags[k.strip()] = v.strip()
    return {"op": "parse_tag_list", "ok": True, "error_code": None, "tags": tags}


def canon_body(body, algo="simple", body_len=None):
    cleaned = body.rstrip("\r\n")
    out = (cleaned + "\r\n") if cleaned else ""
    raw_bytes = out.encode("utf-8")
    if body_len is not None:
        raw_bytes = raw_bytes[:body_len]
    b64 = base64.b64encode(hashlib.sha256(raw_bytes).digest()).decode("ascii")
    return {"op": "canon_body", "ok": True, "error_code": None, "canonical_body": raw_bytes.decode("utf-8", errors="replace"), "body_hash_b64": b64}


def build_signing_input(headers, dkim_header_value, body, dkim_header_name="DKIM-Signature"):
    parsed = parse_tag_list(dkim_header_value)
    if not parsed["ok"]:
        return {"op": "build_signing_input", "ok": False, "error_code": parsed["error_code"], "header_algo": None, "body_algo": None, "body_hash_b64": None, "body_hash_match": None, "signing_input": None, "signing_sha256_hex": None}
    tags = parsed["tags"]
    c_val = tags.get("c", "simple/simple")
    parts = c_val.split("/")
    h_algo = parts[0]
    b_algo = parts[1] if len(parts) > 1 else "simple"
    cb = canon_body(body, b_algo)
    lines = []
    for hname in tags.get("h", "").split(":"):
        hname = hname.strip().lower()
        for hdr in headers:
            if hdr["name"].lower() == hname:
                lines.append(f"{hdr['name']}:{hdr['value']}\r\n")
                break
    stripped = dkim_header_value.replace(tags.get("b", ""), "") if tags.get("b") else dkim_header_value
    lines.append(f"{dkim_header_name}:{stripped}")
    s_in = "".join(lines)
    return {
        "op": "build_signing_input",
        "ok": True,
        "error_code": None,
        "header_algo": h_algo,
        "body_algo": b_algo,
        "body_hash_b64": cb["body_hash_b64"],
        "body_hash_match": cb["body_hash_b64"] == tags.get("bh", ""),
        "signing_input": s_in,
        "signing_sha256_hex": hashlib.sha256(s_in.encode("utf-8")).hexdigest(),
    }


def run_scenario(operations):
    out = []
    for item in operations:
        op = item["op"]
        if op == "parse_tag_list":
            out.append(parse_tag_list(item["value"]))
        elif op == "canon_body":
            out.append(canon_body(item["body"], item["algo"], item.get("body_len")))
        elif op == "build_signing_input":
            out.append(build_signing_input(item["headers"], item["dkim_header_value"], item["body"], item.get("dkim_header_name", "DKIM-Signature")))
    return out
