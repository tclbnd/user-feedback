"""OpenSSH authorized_keys parser and login policy evaluator."""
from __future__ import annotations

import ipaddress

_KEYTYPES = {
    "ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521", "sk-ssh-ed25519@openssh.com", "sk-ecdsa-sha2-nistp256@openssh.com",
}


class SshAuthzError(ValueError):
    """Raised when authorized_keys syntax or request schema is invalid."""


def parse_authorized_keys(text: str) -> list[dict]:
    records = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if parts[0] in _KEYTYPES:
            opts_raw, keytype, key_b64 = "", parts[0], parts[1]
            comment = " ".join(parts[2:]) if len(parts) > 2 else ""
        else:
            opts_raw, keytype, key_b64 = parts[0], parts[1], parts[2]
            comment = " ".join(parts[3:]) if len(parts) > 3 else ""
        caps = {"port_forwarding": True, "agent_forwarding": True, "x11_forwarding": True, "pty": True, "user_rc": True}
        cmd = None
        expiry = None
        from_lists = []
        env = {}
        permitopen = []
        principals = []
        cert_auth = False
        if opts_raw:
            for item in opts_raw.split(","):
                k = item.lower()
                if k == "restrict":
                    caps = {ck: False for ck in caps}
                elif k.startswith("command="):
                    cmd = item.split("=", 1)[1].strip('"')
                elif k.startswith("from="):
                    from_lists.append(item.split("=", 1)[1].strip('"').split(","))
                elif k.startswith("expiry-time="):
                    expiry = item.split("=", 1)[1].strip('"')
        records.append({
            "line": lineno,
            "keytype": keytype,
            "key_base64": key_b64,
            "comment": comment,
            "capabilities": caps,
            "cert_authority": cert_auth,
            "command": cmd,
            "expiry_time": expiry,
            "from": from_lists,
            "environment": env,
            "permitopen": permitopen,
            "principals": principals,
        })
    return records


def evaluate_login(text: str, request: dict) -> dict:
    recs = parse_authorized_keys(text)
    ipaddress.ip_address(request["source_ip"])
    for r in recs:
        if r["keytype"] == request["keytype"] and r["key_base64"] == request["key_base64"]:
            if r["expiry_time"] and request["now_utc"] > r["expiry_time"]:
                return {"allowed": False, "reason": "KEY_EXPIRED", "matched_line": None}
            return {
                "allowed": True,
                "reason": None,
                "matched_line": r["line"],
                "forced_command": r["command"] is not None,
                "effective_command": r["command"] if r["command"] is not None else request.get("requested_command"),
                "pty_granted": bool(request.get("requested_pty", False) and r["capabilities"]["pty"]),
                "forward_granted": None if request.get("requested_forward") is None else r["capabilities"]["port_forwarding"],
                "environment": dict(r["environment"]),
            }
    return {"allowed": False, "reason": "KEY_NOT_FOUND", "matched_line": None}


def evaluate_case(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise SshAuthzError("invalid case name")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise SshAuthzError("operations must be non-empty list")
    results = []
    for item in ops:
        op = item.get("op")
        if op == "parse":
            results.append({"op": "parse", "records": parse_authorized_keys(item["authorized_keys"])})
        elif op == "evaluate":
            results.append({"op": "evaluate", "decision": evaluate_login(item["authorized_keys"], item["request"])})
        else:
            raise SshAuthzError(f"unsupported op: {op}")
    return {"name": payload["name"], "valid": True, "results": results, "error": None}
