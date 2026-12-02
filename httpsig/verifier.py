"""Baseline single-signature HTTP request verifier."""

import base64
import hashlib
import hmac
import re

_INPUT_RE = re.compile(r"^\s*([a-z0-9_.-]+)=(\(([^)]*)\)(.*))$")
_SIG_RE = re.compile(r"^\s*([a-z0-9_.-]+)=:([A-Za-z0-9+/=]+):$")
_KEYID_RE = re.compile(r';keyid="([^"]+)"')


def _extract_headers(raw_headers):
    headers = {}
    if isinstance(raw_headers, list):
        for name, val in raw_headers:
            headers[str(name).lower()] = str(val)
    elif isinstance(raw_headers, dict):
        for name, val in raw_headers.items():
            headers[str(name).lower()] = str(val[0] if isinstance(val, list) else val)
    return headers


def verify_case(case):
    name = str(case.get("name", "unnamed"))
    req = case.get("request") or {}
    headers = _extract_headers(req.get("headers"))
    keys = case.get("keys") or {}

    raw_input = headers.get("signature-input", "")
    raw_sig = headers.get("signature", "")
    m_in = _INPUT_RE.match(raw_input)
    m_sig = _SIG_RE.match(raw_sig)
    if not m_in or not m_sig or m_in.group(1) != m_sig.group(1):
        return {
            "name": name,
            "target": "request",
            "valid": False,
            "error": "unsupported or missing signature headers",
            "results": [],
        }

    label = m_in.group(1)
    sig_params_str = m_in.group(2).strip()
    inner_body = m_in.group(3).strip()
    tail_params = m_in.group(4)
    keyid_match = _KEYID_RE.search(tail_params)
    keyid = keyid_match.group(1) if keyid_match else None
    if not keyid or keyid not in keys:
        return {
            "name": name,
            "target": "request",
            "valid": False,
            "error": None,
            "results": [{
                "label": label,
                "valid": False,
                "keyid": keyid,
                "alg": "hmac-sha256",
                "signature_base": None,
                "error": "unknown keyid",
            }],
        }

    components = re.findall(r'"([^"]+)"', inner_body)
    lines = []
    for comp in components:
        if comp == "@method":
            val = str(req.get("method", ""))
        elif comp in headers:
            val = headers[comp]
        else:
            return {
                "name": name,
                "target": "request",
                "valid": False,
                "error": None,
                "results": [{
                    "label": label,
                    "valid": False,
                    "keyid": keyid,
                    "alg": "hmac-sha256",
                    "signature_base": None,
                    "error": f"unsupported component: {comp}",
                }],
            }
        lines.append(f'"{comp}": {val}')
    lines.append(f'"@signature-params": {sig_params_str}')
    sig_base = "\n".join(lines)

    secret = base64.b64decode(keys[keyid]["secret_b64"])
    expected = hmac.new(secret, sig_base.encode("ascii"), hashlib.sha256).digest()
    actual = base64.b64decode(m_sig.group(2))
    matched = hmac.compare_digest(expected, actual)
    return {
        "name": name,
        "target": "request",
        "valid": matched,
        "error": None,
        "results": [{
            "label": label,
            "valid": matched,
            "keyid": keyid,
            "alg": "hmac-sha256",
            "signature_base": sig_base,
            "error": None if matched else "signature mismatch",
        }],
    }
