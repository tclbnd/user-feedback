"""Baseline SOCKS5 state machine supporting only no-auth IPv4 CONNECT."""
import ipaddress
import struct


def _step(ok, stage, error_code=None, reply_hex=None, selected_method=None, authenticated_user=None, command=None, atyp=None, dst_addr=None, dst_port=None):
    return {
        "ok": ok, "stage": stage, "error_code": error_code, "reply_hex": reply_hex,
        "selected_method": selected_method, "authenticated_user": authenticated_user,
        "command": command, "atyp": atyp, "dst_addr": dst_addr, "dst_port": dst_port,
    }


def run_session(server_methods, frames, credentials=None):
    state = "GREETING"
    steps = []
    for hx in frames:
        raw = bytes.fromhex(hx)
        if state == "GREETING":
            m = raw[2] if len(raw) >= 3 else 0
            state = "REQUEST"
            steps.append(_step(True, "GREETING", reply_hex=f"05{m:02x}", selected_method=m))
        elif state == "REQUEST":
            ip = str(ipaddress.IPv4Address(raw[4:8]))
            port = struct.unpack(">H", raw[8:10])[0]
            state = "ESTABLISHED"
            steps.append(_step(True, "REQUEST", reply_hex="05000001000000000000", command="CONNECT", atyp="ipv4", dst_addr=ip, dst_port=port))
        else:
            steps.append(_step(False, state, error_code="INVALID_STATE"))
    return {"op": "run_session", "final_state": state, "steps": steps}


def parse_udp(hex_str):
    return {
        "op": "parse_udp", "ok": False, "error_code": "UNSUPPORTED_ATYP",
        "atyp": None, "dst_addr": None, "dst_port": None, "payload_len": None, "payload_hex": None,
    }


def run_scenario(operations):
    out = []
    for item in operations:
        if item["op"] == "run_session":
            out.append(run_session(item["server_methods"], item["frames"], credentials=item.get("credentials")))
        elif item["op"] == "parse_udp":
            out.append(parse_udp(item["hex"]))
    return out
