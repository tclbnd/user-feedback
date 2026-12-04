"""OpenSSH authorized_keys parser and login policy evaluator."""
from __future__ import annotations

import base64
import binascii
import ipaddress
import re
from datetime import datetime, timezone

_KEYTYPES = {
    "ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521", "sk-ssh-ed25519@openssh.com", "sk-ecdsa-sha2-nistp256@openssh.com",
}

_BOOLEAN_OPTIONS = {
    "restrict",
    "cert-authority",
    "port-forwarding",
    "agent-forwarding",
    "x11-forwarding",
    "pty",
    "user-rc",
    "no-port-forwarding",
    "no-agent-forwarding",
    "no-x11-forwarding",
    "no-pty",
    "no-user-rc",
}
_VALUE_OPTIONS = {
    "command",
    "expiry-time",
    "from",
    "environment",
    "permitopen",
    "principals",
}
_CAPABILITY_KEYS = (
    "port_forwarding",
    "agent_forwarding",
    "x11_forwarding",
    "pty",
    "user_rc",
)
_POSITIVE_CAP = {
    "port-forwarding": "port_forwarding",
    "agent-forwarding": "agent_forwarding",
    "x11-forwarding": "x11_forwarding",
    "pty": "pty",
    "user-rc": "user_rc",
}
_NEGATIVE_CAP = {
    "no-port-forwarding": "port_forwarding",
    "no-agent-forwarding": "agent_forwarding",
    "no-x11-forwarding": "x11_forwarding",
    "no-pty": "pty",
    "no-user-rc": "user_rc",
}

_BASE64_RE = re.compile(r"^[A-Za-z0-9+/]+={0,2}$")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PORT_RE = re.compile(r"^(0|[1-9][0-9]*)$")
_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class SshAuthzError(ValueError):
    """Raised when authorized_keys syntax or request schema is invalid."""


# ---------------------------------------------------------------------------
# Low-level option lexical analysis
# ---------------------------------------------------------------------------
def _lex_options(opts_raw: str) -> list:
    """Split an option string on commas that are outside double quotes.

    Handles the two supported escapes (``\\"`` and ``\\\\``) inside quoted
    values. Empty options (leading/trailing/double commas) and whitespace
    outside quotes are rejected, as are unterminated quotes and unsupported
    escape sequences.
    """
    tokens = []
    buf = []
    in_quote = False
    i = 0
    n = len(opts_raw)
    while i < n:
        ch = opts_raw[i]
        if in_quote:
            if ch == "\\":
                if i + 1 >= n:
                    raise SshAuthzError("dangling escape in quoted option value")
                nxt = opts_raw[i + 1]
                if nxt not in ('"', "\\"):
                    raise SshAuthzError(f"unsupported escape sequence: \\{nxt}")
                buf.append(ch)
                buf.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_quote = False
                buf.append(ch)
                i += 1
                continue
            buf.append(ch)
            i += 1
            continue
        if ch == '"':
            in_quote = True
            buf.append(ch)
            i += 1
            continue
        if ch in (" ", "\t"):
            raise SshAuthzError("whitespace is not allowed outside quoted option values")
        if ch == ",":
            if not buf:
                raise SshAuthzError("empty option (leading, trailing or double comma)")
            tokens.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    if in_quote:
        raise SshAuthzError("unterminated quoted option value")
    if not buf:
        raise SshAuthzError("empty option (leading, trailing or double comma)")
    tokens.append("".join(buf))
    return tokens


def _unquote(token: str) -> str:
    """Validate a ``name="value"`` token and return its decoded value."""
    if len(token) < 2 or token[0] != '"' or token[-1] != '"':
        raise SshAuthzError(f"option value must be a quoted string: {token}")
    out = []
    i = 1
    end = len(token) - 1
    while i < end:
        ch = token[i]
        if ch == "\\":
            if i + 1 >= end:
                raise SshAuthzError("dangling escape in quoted option value")
            nxt = token[i + 1]
            if nxt not in ('"', "\\"):
                raise SshAuthzError(f"unsupported escape sequence: \\{nxt}")
            out.append(nxt)
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _split_name_value(token: str) -> tuple:
    """Split ``name="value"``; the value part must be a complete quoted string."""
    if "=" not in token:
        raise SshAuthzError(f"option requires a quoted value: {token}")
    name, quoted = token.split("=", 1)
    return name.lower(), _unquote(quoted)


# ---------------------------------------------------------------------------
# Value validation helpers
# ---------------------------------------------------------------------------
def _is_strict_base64(data: str) -> bool:
    if not data or not _BASE64_RE.match(data):
        return False
    if len(data) % 4 != 0:
        return False
    try:
        decoded = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return False
    return len(decoded) >= 1


def _parse_expiry(raw: str) -> str:
    value = raw
    if value.endswith("Z"):
        digits = value[:-1]
    else:
        digits = value
    if not digits.isdigit() or len(digits) not in (8, 12, 14):
        raise SshAuthzError(f"invalid expiry-time format: {raw}")
    padded = digits.ljust(14, "0")
    try:
        dt = datetime.strptime(padded, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise SshAuthzError(f"invalid expiry-time calendar date: {raw}") from exc
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_endpoint(raw: str, allow_wildcard_port: bool) -> dict:
    if not raw or any(ch in raw for ch in (" ", "\t")):
        raise SshAuthzError(f"invalid host:port endpoint: {raw}")
    if raw.startswith("["):
        close = raw.find("]")
        if close <= 1 or close == len(raw) - 1 or raw[close + 1] != ":":
            raise SshAuthzError(f"invalid bracketed IPv6 endpoint: {raw}")
        host_part = raw[1:close]
        port_part = raw[close + 2:]
        try:
            host = str(ipaddress.IPv6Address(host_part).compressed)
        except ValueError as exc:
            raise SshAuthzError(f"invalid IPv6 address in endpoint: {raw}") from exc
    else:
        if raw.count(":") != 1:
            raise SshAuthzError(f"endpoint must be host:port (IPv6 needs brackets): {raw}")
        host_part, port_part = raw.split(":", 1)
        if not host_part:
            raise SshAuthzError(f"empty host in endpoint: {raw}")
        host = host_part.lower()
    if port_part == "*":
        if not allow_wildcard_port:
            raise SshAuthzError("requested_forward port must be a concrete port 1..65535")
        port = "*"
    else:
        if not _PORT_RE.match(port_part):
            raise SshAuthzError(f"invalid port in endpoint: {raw}")
        port = int(port_part)
        if not 1 <= port <= 65535:
            raise SshAuthzError(f"port out of range in endpoint: {raw}")
    return {"host": host, "port": port}


# ---------------------------------------------------------------------------
# authorized_keys parsing
# ---------------------------------------------------------------------------
def parse_authorized_keys(text: str) -> list:
    if not isinstance(text, str):
        raise SshAuthzError("authorized_keys payload must be a string")
    records = []
    for lineno, raw_line in enumerate(text.split("\n"), 1):
        line = raw_line.rstrip("\r").strip()
        if not line or line.startswith("#"):
            continue
        records.append(_parse_line(line, lineno))
    return records


def _first_token_end(line: str) -> int:
    """Return index of the first unquoted ASCII space/tab, or len(line)."""
    in_quote = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_quote:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_quote = False
            i += 1
            continue
        if ch == '"':
            in_quote = True
        elif ch in (" ", "\t"):
            return i
        i += 1
    if in_quote:
        raise SshAuthzError("unterminated quoted option value")
    return n


def _parse_line(line: str, lineno: int) -> dict:
    end = _first_token_end(line)
    first = line[:end]
    rest = line[end:].split()
    if first in _KEYTYPES:
        opts_raw = ""
        keytype = first
        if len(rest) < 1:
            raise SshAuthzError(f"line {lineno}: missing base64 key")
        key_b64 = rest[0]
        comment = " ".join(rest[1:])
    else:
        opts_raw = first
        if len(rest) < 2:
            raise SshAuthzError(f"line {lineno}: expected <keytype> <base64-key> after options")
        keytype, key_b64 = rest[0], rest[1]
        if keytype not in _KEYTYPES:
            raise SshAuthzError(f"line {lineno}: unsupported keytype {keytype}")
        comment = " ".join(rest[2:])
    if not _is_strict_base64(key_b64):
        raise SshAuthzError(f"line {lineno}: invalid base64 public key")

    caps = {key: True for key in _CAPABILITY_KEYS}
    # no-* switches are security-monotonic: they win over any positive switch
    # regardless of the order in which the options appear, so collect them and
    # apply them as a final pass.
    denied_caps = set()
    cmd = None
    expiry = None
    from_lists = []
    env = {}
    permitopen = []
    principals = []
    cert_auth = False

    if opts_raw:
        for token in _lex_options(opts_raw):
            name_lower = token.split("=", 1)[0].lower()
            if name_lower in _BOOLEAN_OPTIONS:
                if "=" in token:
                    raise SshAuthzError(f"boolean option must not carry a value: {token}")
                if name_lower == "restrict":
                    caps = {key: False for key in _CAPABILITY_KEYS}
                elif name_lower == "cert-authority":
                    cert_auth = True
                elif name_lower in _POSITIVE_CAP:
                    caps[_POSITIVE_CAP[name_lower]] = True
                else:
                    denied_caps.add(_NEGATIVE_CAP[name_lower])
                continue
            if name_lower not in _VALUE_OPTIONS or "=" not in token:
                raise SshAuthzError(f"unknown or malformed option: {token}")
            name, value = _split_name_value(token)
            if name == "command":
                if cmd is not None:
                    raise SshAuthzError("command option may not appear more than once per line")
                cmd = value
            elif name == "expiry-time":
                if expiry is not None:
                    raise SshAuthzError("expiry-time option may not appear more than once per line")
                expiry = _parse_expiry(value)
            elif name == "from":
                patterns = value.split(",")
                if not value or any(p == "" or p == "!" for p in patterns):
                    raise SshAuthzError("from option requires a non-empty, comma-separated pattern list")
                from_lists.append(patterns)
            elif name == "environment":
                if "=" not in value:
                    raise SshAuthzError(f"environment option must be NAME=VALUE: {token}")
                env_name, env_value = value.split("=", 1)
                if not _ENV_NAME_RE.match(env_name):
                    raise SshAuthzError(f"invalid environment variable name: {env_name}")
                env[env_name] = env_value
            elif name == "permitopen":
                permitopen.append(_parse_endpoint(value, allow_wildcard_port=True))
            elif name == "principals":
                names = value.split(",")
                if not value or any(p == "" for p in names):
                    raise SshAuthzError("principals option requires non-empty comma-separated names")
                for principal in names:
                    if principal not in principals:
                        principals.append(principal)
            else:  # pragma: no cover - guarded by the membership check above
                raise SshAuthzError(f"unknown option: {name}")

    for cap_key in denied_caps:
        caps[cap_key] = False

    return {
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
    }


# ---------------------------------------------------------------------------
# from-pattern matching (ssh_config(5) PATTERNS semantics)
# ---------------------------------------------------------------------------
def _pattern_is_network(pattern: str) -> bool:
    if "*" in pattern or "?" in pattern or "." not in pattern and ":" not in pattern:
        return False
    try:
        ipaddress.ip_network(pattern, strict=False)
    except ValueError:
        return False
    return True


def _wildcard_match(pattern: str, text: str) -> bool:
    """Case-insensitive full match; '[' and ']' are literal, not character classes."""
    translated = re.escape(pattern.lower())
    translated = translated.replace(r"\*", ".*").replace(r"\?", ".")
    return re.fullmatch(translated, text.lower()) is not None


def _match_single_pattern(pattern: str, source_ip: str, source_host) -> bool:
    negated = pattern.startswith("!")
    body = pattern[1:] if negated else pattern
    if not body:
        raise SshAuthzError("negation pattern must not be empty")
    if _pattern_is_network(body):
        net = ipaddress.ip_network(body, strict=False)
        try:
            ip_obj = ipaddress.ip_address(source_ip)
        except ValueError as exc:
            raise SshAuthzError(f"invalid source_ip: {source_ip}") from exc
        hit = ip_obj.version == net.version and ip_obj in net
    else:
        hit = _wildcard_match(body, source_ip)
        if not hit and source_host:
            hit = _wildcard_match(body, source_host)
    return hit


def _from_list_allows(patterns: list, source_ip: str, source_host) -> bool:
    positive_hit = False
    for pattern in patterns:
        if _match_single_pattern(pattern, source_ip, source_host):
            if pattern.startswith("!"):
                return False  # negative match vetoes the whole list
            positive_hit = True
    return positive_hit


def _source_allowed(record: dict, source_ip: str, source_host) -> bool:
    for patterns in record["from"]:
        if not _from_list_allows(patterns, source_ip, source_host):
            return False
    return True


# ---------------------------------------------------------------------------
# Login evaluation
# ---------------------------------------------------------------------------
def _validate_request(request: dict) -> dict:
    if not isinstance(request, dict):
        raise SshAuthzError("request must be an object")
    for field in ("keytype", "key_base64", "source_ip", "now_utc"):
        if field not in request:
            raise SshAuthzError(f"request missing required field: {field}")
        if not isinstance(request[field], str) or not request[field]:
            raise SshAuthzError(f"request field {field} must be a non-empty string")
    if request["keytype"] not in _KEYTYPES:
        raise SshAuthzError(f"unsupported request keytype: {request['keytype']}")
    try:
        ipaddress.ip_address(request["source_ip"])
    except ValueError as exc:
        raise SshAuthzError(f"invalid request source_ip: {request['source_ip']}") from exc
    if not _ISO_UTC_RE.match(request["now_utc"]):
        raise SshAuthzError("now_utc must be YYYY-MM-DDTHH:MM:SSZ")
    try:
        datetime.strptime(request["now_utc"], "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise SshAuthzError("now_utc is not a valid calendar timestamp") from exc
    source_host = request.get("source_host")
    if source_host is not None and not isinstance(source_host, str):
        raise SshAuthzError("source_host must be a string or null")
    requested_command = request.get("requested_command")
    if requested_command is not None and not isinstance(requested_command, str):
        raise SshAuthzError("requested_command must be a string or null")
    if not isinstance(request.get("requested_pty", False), bool):
        raise SshAuthzError("requested_pty must be a strict boolean")
    requested_forward = request.get("requested_forward")
    if requested_forward is not None:
        if not isinstance(requested_forward, str):
            raise SshAuthzError("requested_forward must be a host:port string or null")
        _parse_endpoint(requested_forward, allow_wildcard_port=False)
    return request


def _endpoint_matches(target: dict, entry: dict) -> bool:
    target_ip = _try_ip(target["host"])
    entry_ip = _try_ip(entry["host"])
    if target_ip is not None and entry_ip is not None:
        if target_ip.version != entry_ip.version or target_ip != entry_ip:
            return False
    elif target["host"].lower() != entry["host"].lower():
        return False
    return entry["port"] == "*" or entry["port"] == target["port"]


def _try_ip(host: str):
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def evaluate_login(text: str, request: dict) -> dict:
    request = _validate_request(request)
    records = parse_authorized_keys(text)
    candidates = [
        r for r in records
        if r["keytype"] == request["keytype"] and r["key_base64"] == request["key_base64"]
    ]
    if not candidates:
        return {"allowed": False, "reason": "KEY_NOT_FOUND", "matched_line": None}

    now_utc = request["now_utc"]
    source_ip = request["source_ip"]
    source_host = request.get("source_host") or None
    saw_source_denial = False
    for record in candidates:
        if record["expiry_time"] is not None and now_utc >= record["expiry_time"]:
            continue  # expired at (or after) the exact expiry second -> skip
        if not _source_allowed(record, source_ip, source_host):
            saw_source_denial = True
            continue
        return _allow_decision(record, request)
    if saw_source_denial:
        return {"allowed": False, "reason": "SOURCE_DENIED", "matched_line": None}
    return {"allowed": False, "reason": "KEY_EXPIRED", "matched_line": None}


def _allow_decision(record: dict, request: dict) -> dict:
    requested_forward = request.get("requested_forward")
    if requested_forward is None:
        forward_granted = None
    elif not record["capabilities"]["port_forwarding"]:
        forward_granted = False
    elif not record["permitopen"]:
        forward_granted = True
    else:
        target = _parse_endpoint(requested_forward, allow_wildcard_port=False)
        forward_granted = any(_endpoint_matches(target, entry) for entry in record["permitopen"])
    return {
        "allowed": True,
        "reason": None,
        "matched_line": record["line"],
        "forced_command": record["command"] is not None,
        "effective_command": record["command"]
        if record["command"] is not None
        else request.get("requested_command"),
        "pty_granted": bool(request.get("requested_pty", False) and record["capabilities"]["pty"]),
        "forward_granted": forward_granted,
        "environment": {key: record["environment"][key] for key in sorted(record["environment"])},
    }


def evaluate_case(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise SshAuthzError("invalid case name")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise SshAuthzError("operations must be non-empty list")
    results = []
    for item in ops:
        if not isinstance(item, dict):
            raise SshAuthzError("each operation must be an object")
        ak = item.get("authorized_keys")
        if not isinstance(ak, str):
            raise SshAuthzError("operation requires a string authorized_keys field")
        op = item.get("op")
        if op == "parse":
            results.append({"op": "parse", "records": parse_authorized_keys(ak)})
        elif op == "evaluate":
            results.append({"op": "evaluate", "decision": evaluate_login(ak, item.get("request"))})
        else:
            raise SshAuthzError(f"unsupported op: {op}")
    return {"name": payload["name"], "valid": True, "results": results, "error": None}
