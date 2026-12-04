"""SOCKS5 server-side protocol state machine and UDP encapsulation parser.

Implements RFC 1928 (SOCKS5 greeting/request/UDP encapsulation) and
RFC 1929 (username/password sub-negotiation, version 0x01).
"""
import ipaddress

SOCKS_VERSION = 0x05
AUTH_VERSION = 0x01

METHOD_NO_AUTH = 0x00
METHOD_USERPASS = 0x02
METHOD_NO_ACCEPTABLE = 0xFF
SUPPORTED_METHODS = (METHOD_NO_AUTH, METHOD_USERPASS)

COMMANDS = {0x01: "CONNECT", 0x02: "BIND", 0x03: "UDP_ASSOCIATE"}
ATYP_NAMES = {0x01: "ipv4", 0x03: "domain", 0x04: "ipv6"}

REP_SUCCESS = 0x00
REP_COMMAND_UNSUPPORTED = 0x07
REP_ATYP_UNSUPPORTED = 0x08

TERMINAL_STATES = ("ESTABLISHED", "CLOSED")


class _ProtoError(Exception):
    """Protocol violation carrying an error code and an optional reply frame."""

    def __init__(self, code, reply_hex=None):
        super().__init__(code)
        self.code = code
        self.reply_hex = reply_hex


def _step(ok, stage, error_code=None, reply_hex=None, selected_method=None,
          authenticated_user=None, command=None, atyp=None, dst_addr=None,
          dst_port=None):
    return {
        "ok": ok, "stage": stage, "error_code": error_code, "reply_hex": reply_hex,
        "selected_method": selected_method, "authenticated_user": authenticated_user,
        "command": command, "atyp": atyp, "dst_addr": dst_addr, "dst_port": dst_port,
    }


def _rep_reply(rep):
    """Build a REQUEST reply with BND.ADDR 0.0.0.0 and BND.PORT 0."""
    return f"05{rep:02x}0001000000000000"


def _validate_domain(raw):
    try:
        name = raw.decode("ascii")
    except UnicodeDecodeError:
        raise _ProtoError("INVALID_DOMAIN")
    if not name or len(name) > 253:
        raise _ProtoError("INVALID_DOMAIN")
    for label in name.split("."):
        if not 1 <= len(label) <= 63:
            raise _ProtoError("INVALID_DOMAIN")
        if label.startswith("-") or label.endswith("-"):
            raise _ProtoError("INVALID_DOMAIN")
        if not all(ch.isalnum() or ch == "-" for ch in label):
            raise _ProtoError("INVALID_DOMAIN")
    return name


def _parse_address(raw, offset):
    """Parse ATYP + DST.ADDR starting at offset.

    Returns (atyp_name, address_str, next_offset).
    """
    if offset >= len(raw):
        raise _ProtoError("TRUNCATED")
    atyp = raw[offset]
    if atyp == 0x01:
        end = offset + 5
        if end > len(raw):
            raise _ProtoError("TRUNCATED")
        return "ipv4", str(ipaddress.IPv4Address(raw[offset + 1:end])), end
    if atyp == 0x03:
        if offset + 2 > len(raw):
            raise _ProtoError("TRUNCATED")
        length = raw[offset + 1]
        end = offset + 2 + length
        if end > len(raw):
            raise _ProtoError("TRUNCATED")
        return "domain", _validate_domain(raw[offset + 2:end]), end
    if atyp == 0x04:
        end = offset + 17
        if end > len(raw):
            raise _ProtoError("TRUNCATED")
        return "ipv6", str(ipaddress.IPv6Address(raw[offset + 1:end])), end
    raise _ProtoError("UNSUPPORTED_ATYP")


def _parse_greeting(raw):
    if len(raw) < 2:
        raise _ProtoError("TRUNCATED")
    if raw[0] != SOCKS_VERSION:
        raise _ProtoError("INVALID_VERSION")
    nmethods = raw[1]
    if len(raw) < 2 + nmethods:
        raise _ProtoError("TRUNCATED")
    if len(raw) > 2 + nmethods:
        raise _ProtoError("TRAILING_BYTES")
    return set(raw[2:2 + nmethods])


def _parse_auth(raw):
    if len(raw) < 2:
        raise _ProtoError("TRUNCATED")
    if raw[0] != AUTH_VERSION:
        raise _ProtoError("INVALID_VERSION")
    ulen = raw[1]
    if len(raw) < 2 + ulen + 1:
        raise _ProtoError("TRUNCATED")
    plen = raw[2 + ulen]
    expected = 2 + ulen + 1 + plen
    if len(raw) < expected:
        raise _ProtoError("TRUNCATED")
    if len(raw) > expected:
        raise _ProtoError("TRAILING_BYTES")
    uname = raw[2:2 + ulen].decode("utf-8", errors="replace")
    passwd = raw[3 + ulen:expected].decode("utf-8", errors="replace")
    return uname, passwd


def _parse_request(raw):
    if len(raw) < 4:
        raise _ProtoError("TRUNCATED")
    if raw[0] != SOCKS_VERSION:
        raise _ProtoError("INVALID_VERSION")
    if raw[2] != 0x00:
        raise _ProtoError("INVALID_RESERVED")
    cmd = raw[1]
    if cmd not in COMMANDS:
        raise _ProtoError("UNSUPPORTED_COMMAND",
                          reply_hex=_rep_reply(REP_COMMAND_UNSUPPORTED))
    if raw[3] not in ATYP_NAMES:
        raise _ProtoError("UNSUPPORTED_ATYP",
                          reply_hex=_rep_reply(REP_ATYP_UNSUPPORTED))
    atyp, addr, end = _parse_address(raw, 3)
    if len(raw) < end + 2:
        raise _ProtoError("TRUNCATED")
    if len(raw) > end + 2:
        raise _ProtoError("TRAILING_BYTES")
    port = int.from_bytes(raw[end:end + 2], "big")
    return COMMANDS[cmd], atyp, addr, port


def run_session(server_methods, frames, credentials=None):
    credentials = credentials or {}
    state = "GREETING"
    steps = []
    for hx in frames:
        if state in TERMINAL_STATES:
            steps.append(_step(False, state, error_code="INVALID_STATE"))
            continue
        try:
            raw = bytes.fromhex(hx)
        except ValueError:
            steps.append(_step(False, state, error_code="INVALID_HEX"))
            state = "CLOSED"
            continue
        try:
            if state == "GREETING":
                offered = _parse_greeting(raw)
                selected = next(
                    (m for m in server_methods
                     if m in SUPPORTED_METHODS and m in offered),
                    None,
                )
                if selected is None:
                    steps.append(_step(False, "GREETING",
                                       error_code="NO_ACCEPTABLE_METHOD",
                                       reply_hex=f"05{METHOD_NO_ACCEPTABLE:02x}"))
                    state = "CLOSED"
                else:
                    steps.append(_step(True, "GREETING",
                                       reply_hex=f"05{selected:02x}",
                                       selected_method=selected))
                    state = "AUTH" if selected == METHOD_USERPASS else "REQUEST"
            elif state == "AUTH":
                uname, passwd = _parse_auth(raw)
                if uname in credentials and credentials[uname] == passwd:
                    steps.append(_step(True, "AUTH", reply_hex="0100",
                                       authenticated_user=uname))
                    state = "REQUEST"
                else:
                    steps.append(_step(False, "AUTH", error_code="AUTH_FAILED",
                                       reply_hex="0101"))
                    state = "CLOSED"
            else:  # REQUEST
                command, atyp, addr, port = _parse_request(raw)
                steps.append(_step(True, "REQUEST",
                                   reply_hex=_rep_reply(REP_SUCCESS),
                                   command=command, atyp=atyp, dst_addr=addr,
                                   dst_port=port))
                state = "ESTABLISHED"
        except _ProtoError as exc:
            steps.append(_step(False, state, error_code=exc.code,
                               reply_hex=exc.reply_hex))
            state = "CLOSED"
    return {"op": "run_session", "final_state": state, "steps": steps}


def parse_udp(hex_str):
    result = {
        "op": "parse_udp", "ok": False, "error_code": None, "atyp": None,
        "dst_addr": None, "dst_port": None, "payload_len": None,
        "payload_hex": None,
    }
    try:
        raw = bytes.fromhex(hex_str)
    except ValueError:
        result["error_code"] = "INVALID_HEX"
        return result
    try:
        if len(raw) < 4:
            raise _ProtoError("TRUNCATED")
        if raw[0] != 0x00 or raw[1] != 0x00:
            raise _ProtoError("INVALID_RESERVED")
        if raw[2] != 0x00:
            raise _ProtoError("FRAGMENTATION_UNSUPPORTED")
        atyp, addr, end = _parse_address(raw, 3)
        if len(raw) < end + 2:
            raise _ProtoError("TRUNCATED")
        port = int.from_bytes(raw[end:end + 2], "big")
        payload = raw[end + 2:]
    except _ProtoError as exc:
        result["error_code"] = exc.code
        return result
    result.update(ok=True, atyp=atyp, dst_addr=addr, dst_port=port,
                  payload_len=len(payload), payload_hex=payload.hex())
    return result


def run_scenario(operations):
    out = []
    for item in operations:
        if item["op"] == "run_session":
            out.append(run_session(item["server_methods"], item["frames"], credentials=item.get("credentials")))
        elif item["op"] == "parse_udp":
            out.append(parse_udp(item["hex"]))
    return out
