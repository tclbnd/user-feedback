"""FastCGI 1.0 multiplexed record-stream reassembler and Name-Value codec.

Implements the wire format from the FastCGI 1.0 specification:

* 8-byte fixed record headers (``>BBHHBB``) with version, type, requestId,
  contentLength, paddingLength and a reserved byte;
* management records (requestId == 0: GET_VALUES / GET_VALUES_RESULT /
  UNKNOWN_TYPE) versus application records (requestId != 0);
* per-request reassembly of interleaved (multiplexed) streams, including
  PARAMS pairs that span multiple records;
* the section 3.4 variable-length Name-Value encoding (1-byte lengths below
  128, 4-byte lengths with the high bit set otherwise);
* strict protocol validation with stable error codes.
"""
import struct

# --- FastCGI 1.0 constants -------------------------------------------------

FCGI_VERSION_1 = 1
HEADER_SIZE = 8
HEADER_STRUCT = struct.Struct(">BBHHBB")
MAX_NV_LENGTH = 0x0FFFFFFF  # 28 usable bits in a 4-byte length word

# Record types (FastCGI 1.0, section 8).
FCGI_BEGIN_REQUEST = 1
FCGI_ABORT_REQUEST = 2
FCGI_END_REQUEST = 3
FCGI_PARAMS = 4
FCGI_STDIN = 5
FCGI_STDOUT = 6
FCGI_STDERR = 7
FCGI_DATA = 8
FCGI_GET_VALUES = 9
FCGI_GET_VALUES_RESULT = 10
FCGI_UNKNOWN_TYPE = 11

RECORD_TYPES = {
    FCGI_BEGIN_REQUEST: "BEGIN_REQUEST",
    FCGI_ABORT_REQUEST: "ABORT_REQUEST",
    FCGI_END_REQUEST: "END_REQUEST",
    FCGI_PARAMS: "PARAMS",
    FCGI_STDIN: "STDIN",
    FCGI_STDOUT: "STDOUT",
    FCGI_STDERR: "STDERR",
    FCGI_DATA: "DATA",
    FCGI_GET_VALUES: "GET_VALUES",
    FCGI_GET_VALUES_RESULT: "GET_VALUES_RESULT",
    FCGI_UNKNOWN_TYPE: "UNKNOWN_TYPE",
}
MANAGEMENT_TYPES = {FCGI_GET_VALUES, FCGI_GET_VALUES_RESULT, FCGI_UNKNOWN_TYPE}
STREAM_TYPES = {FCGI_PARAMS, FCGI_STDIN, FCGI_STDOUT, FCGI_STDERR, FCGI_DATA}

# Roles carried by FCGI_BEGIN_REQUEST (section 6.2).
ROLES = {1: "RESPONDER", 2: "AUTHORIZER", 3: "FILTER"}

# Protocol statuses carried by FCGI_END_REQUEST (section 6.3).
PROTOCOL_STATUSES = {
    1: "REQUEST_COMPLETE",
    2: "CANT_MPX_CONN",
    3: "OVERLOADED",
    4: "UNKNOWN_ROLE",
    5: "UNIMPLEMENTED",
    6: "UNSUPPORTED_VERSION",
}

# Fixed body sizes dictated by the specification.
BEGIN_REQUEST_BODY_LEN = 8
END_REQUEST_BODY_LEN = 8
ABORT_REQUEST_BODY_LEN = 0
UNKNOWN_TYPE_BODY_LEN = 8


class ProtocolError(Exception):
    """Raised internally while walking a record stream; carries an error code."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class NVError(Exception):
    """Raised for malformed Name-Value pairs."""


# --- Error response helpers ------------------------------------------------

def _parse_error(code, record_count=0):
    return {
        "op": "parse_stream",
        "ok": False,
        "error_code": code,
        "record_count": record_count,
        "management": [],
        "requests": [],
    }


def _encode_error(code):
    return {"op": "encode_nv", "ok": False, "error_code": code, "hex": None}


# --- Section 3.4 Name-Value variable-length encoding -----------------------

def _encode_length(length):
    """Encode one length word: 1 byte below 128, 4 bytes (high bit) above."""
    if length < 0 or length > MAX_NV_LENGTH:
        raise NVError("nv length out of range")
    if length < 128:
        return bytes((length,))
    return struct.pack(">I", length | 0x80000000)


def _read_length(buf, off):
    """Return (length, new_offset) for a length word at off."""
    if off >= len(buf):
        raise NVError("truncated nv length")
    first = buf[off]
    if first < 128:
        return first, off + 1
    if off + 4 > len(buf):
        raise NVError("truncated 4-byte nv length")
    return struct.unpack(">I", buf[off:off + 4])[0] & 0x7FFFFFFF, off + 4


def encode_nv(pairs):
    """Encode Name-Value pairs using the section 3.4 variable-length format."""
    if not isinstance(pairs, list):
        return _encode_error("INVALID_NV")
    out = bytearray()
    for pair in pairs:
        if not isinstance(pair, dict) or not isinstance(pair.get("name"), str) \
                or not isinstance(pair.get("value"), str):
            return _encode_error("INVALID_NV")
        try:
            name = pair["name"].encode("utf-8")
            value = pair["value"].encode("utf-8")
            out += _encode_length(len(name))
            out += _encode_length(len(value))
        except (NVError, UnicodeEncodeError):
            return _encode_error("INVALID_NV")
        out += name
        out += value
    return {
        "op": "encode_nv",
        "ok": True,
        "error_code": None,
        "hex": bytes(out).hex(),
    }


def decode_nv(buf):
    """Decode a Name-Value buffer into a dict; raises NVError on malformed input."""
    result = {}
    off = 0
    total = len(buf)
    while off < total:
        name_len, off = _read_length(buf, off)
        value_len, off = _read_length(buf, off)
        if name_len < 0 or value_len < 0 or off + name_len + value_len > total:
            raise NVError("nv pair exceeds buffer")
        try:
            name = bytes(buf[off:off + name_len]).decode("utf-8")
            off += name_len
            value = bytes(buf[off:off + value_len]).decode("utf-8")
            off += value_len
        except UnicodeDecodeError as exc:
            raise NVError("non-utf8 nv payload") from exc
        result[name] = value
    return result


# --- Per-request stream state ----------------------------------------------

def _new_request(request_id):
    return {
        "request_id": request_id,
        "role": None,
        "keep_conn": None,
        "params": {},
        "params_pending": bytearray(),
        "params_closed": False,
        "stdin_parts": [],
        "stdin_closed": False,
        "stdout_parts": [],
        "stdout_closed": False,
        # STDERR / DATA are tracked for state validation but not emitted.
        "stderr_parts": [],
        "stderr_closed": False,
        "data_parts": [],
        "data_closed": False,
        "aborted": False,
        "end_request": None,
    }


def _request_view(state):
    """Project internal state onto the documented output schema."""
    return {
        "request_id": state["request_id"],
        "role": state["role"],
        "keep_conn": state["keep_conn"],
        "params": state["params"],
        "params_closed": state["params_closed"],
        "stdin_hex": b"".join(state["stdin_parts"]).hex(),
        "stdin_closed": state["stdin_closed"],
        "stdout_hex": b"".join(state["stdout_parts"]).hex(),
        "stdout_closed": state["stdout_closed"],
        "aborted": state["aborted"],
        "end_request": state["end_request"],
    }


# --- Record stream parsing -------------------------------------------------

def parse_stream(hex_str):
    """Parse a hex-encoded FastCGI 1.0 multiplexed record stream."""
    if not isinstance(hex_str, str):
        return _parse_error("INVALID_HEX")
    try:
        raw = bytes.fromhex(hex_str)
    except ValueError:
        return _parse_error("INVALID_HEX")

    requests = {}
    management = []
    record_count = 0
    off = 0
    total = len(raw)

    try:
        while off < total:
            # 1. Fixed 8-byte header must be fully present.
            if off + HEADER_SIZE > total:
                raise ProtocolError("TRUNCATED")
            version, rec_type, request_id, content_len, padding_len, _reserved = \
                HEADER_STRUCT.unpack(raw[off:off + HEADER_SIZE])
            body_start = off + HEADER_SIZE
            body_end = body_start + content_len
            pad_end = body_end + padding_len
            # 2. Body and padding must both fit in the remaining buffer.
            if pad_end > total:
                raise ProtocolError("TRUNCATED")
            body = raw[body_start:body_end]
            off = pad_end
            record_count += 1

            # 3. Version / type / requestId domain validation.
            if version != FCGI_VERSION_1:
                raise ProtocolError("INVALID_VERSION")
            if rec_type not in RECORD_TYPES:
                raise ProtocolError("INVALID_TYPE")
            is_management = rec_type in MANAGEMENT_TYPES
            if is_management != (request_id == 0):
                raise ProtocolError("INVALID_REQUEST_ID")

            if is_management:
                _handle_management(rec_type, body, management)
            else:
                _handle_application(rec_type, request_id, body, requests)

        # Flush PARAMS pairs that were never terminated by a zero-length record.
        for state in requests.values():
            if state["params_pending"] and not state["params_closed"]:
                try:
                    state["params"] = decode_nv(bytes(state["params_pending"]))
                except NVError as exc:
                    raise ProtocolError("INVALID_NV") from exc
    except ProtocolError as exc:
        return _parse_error(exc.code, record_count)

    return {
        "op": "parse_stream",
        "ok": True,
        "error_code": None,
        "record_count": record_count,
        "management": management,
        "requests": [_request_view(requests[rid]) for rid in sorted(requests)],
    }


def _handle_management(rec_type, body, management):
    if rec_type == FCGI_UNKNOWN_TYPE:
        if len(body) != UNKNOWN_TYPE_BODY_LEN:
            raise ProtocolError("INVALID_BODY_LENGTH")
        management.append({
            "type": "UNKNOWN_TYPE",
            "values": {},
            "unknown_type": body[0],
        })
        return
    # GET_VALUES / GET_VALUES_RESULT carry a Name-Value sequence.
    try:
        values = decode_nv(bytes(body))
    except NVError as exc:
        raise ProtocolError("INVALID_NV") from exc
    management.append({"type": RECORD_TYPES[rec_type], "values": values})


def _handle_application(rec_type, request_id, body, requests):
    if rec_type == FCGI_BEGIN_REQUEST:
        if len(body) != BEGIN_REQUEST_BODY_LEN:
            raise ProtocolError("INVALID_BODY_LENGTH")
        if request_id in requests:
            raise ProtocolError("DUPLICATE_REQUEST")
        role_id, flags = struct.unpack(">HB", body[:3])
        state = _new_request(request_id)
        state["role"] = ROLES.get(role_id)
        state["keep_conn"] = bool(flags & 0x01)
        requests[request_id] = state
        return

    state = requests.get(request_id)
    if state is None:
        raise ProtocolError("UNKNOWN_REQUEST")
    # No application records are accepted once the request has ended.
    if state["end_request"] is not None:
        raise ProtocolError("STREAM_ALREADY_CLOSED")

    if rec_type == FCGI_ABORT_REQUEST:
        if len(body) != ABORT_REQUEST_BODY_LEN:
            raise ProtocolError("INVALID_BODY_LENGTH")
        state["aborted"] = True
        return

    if rec_type == FCGI_END_REQUEST:
        if len(body) != END_REQUEST_BODY_LEN:
            raise ProtocolError("INVALID_BODY_LENGTH")
        app_status, protocol_status = struct.unpack(">IB", body[:5])
        state["end_request"] = {
            "app_status": app_status,
            "protocol_status": protocol_status,
            "protocol_status_name": PROTOCOL_STATUSES.get(protocol_status),
        }
        return

    if rec_type in STREAM_TYPES:
        _handle_stream(rec_type, body, state)
        return

    # A defined record type used in an invalid context.
    raise ProtocolError("INVALID_TYPE")


def _handle_stream(rec_type, body, state):
    closed_attr = {
        FCGI_PARAMS: "params_closed",
        FCGI_STDIN: "stdin_closed",
        FCGI_STDOUT: "stdout_closed",
        FCGI_STDERR: "stderr_closed",
        FCGI_DATA: "data_closed",
    }[rec_type]
    if state[closed_attr]:
        raise ProtocolError("STREAM_ALREADY_CLOSED")

    if len(body) == 0:
        # Zero-length record closes the stream.
        if rec_type == FCGI_PARAMS:
            try:
                state["params"] = decode_nv(bytes(state["params_pending"]))
            except NVError as exc:
                raise ProtocolError("INVALID_NV") from exc
        state[closed_attr] = True
        return

    if rec_type == FCGI_PARAMS:
        state["params_pending"].extend(body)
    elif rec_type == FCGI_STDIN:
        state["stdin_parts"].append(bytes(body))
    elif rec_type == FCGI_STDOUT:
        state["stdout_parts"].append(bytes(body))
    elif rec_type == FCGI_STDERR:
        state["stderr_parts"].append(bytes(body))
    else:  # FCGI_DATA
        state["data_parts"].append(bytes(body))


# --- Scenario driver -------------------------------------------------------

def run_scenario(operations):
    out = []
    for item in operations:
        if item["op"] == "parse_stream":
            out.append(parse_stream(item["hex"]))
        elif item["op"] == "encode_nv":
            out.append(encode_nv(item["pairs"]))
    return out
