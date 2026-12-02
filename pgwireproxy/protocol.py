"""PostgreSQL wire protocol frame decoder and session auditor.

Implements bidirectional frame dissection for the PostgreSQL
Frontend/Backend Wire Protocol v3.0, covering:

* startup phase negotiation: SSLRequest / GSSENCRequest encryption
  handshakes (including the backend's single-byte S/N/G responses),
  CancelRequest and the regular StartupMessage;
* all v3.0 authentication requests (cleartext, MD5, GSS/SSPI, SASL ...)
  plus the frontend's password / SASL / GSS responses;
* the simple query protocol and the extended query pipeline
  (Parse/Bind/Describe/Execute/Close/Sync/Flush and their completions);
* result sets with explicit NULL-vs-empty and text-vs-binary distinction;
* ErrorResponse / NoticeResponse field-level decomposition;
* strict frame-boundary enforcement (truncated headers, invalid length
  words, trailing bytes inside a frame, unterminated strings).
"""
import base64
import struct

MAX_FRAME_LENGTH = 1 << 30  # 1 GiB, the protocol's architectural ceiling

_SSL_REQUEST_CODE = 80877103
_GSSENC_REQUEST_CODE = 80877104
_CANCEL_REQUEST_CODE = 80877102

_AUTH_NAMES = {
    0: "AuthenticationOk",
    2: "AuthenticationKerberosV5",
    3: "AuthenticationCleartextPassword",
    5: "AuthenticationMD5Password",
    6: "AuthenticationSCMCredential",
    7: "AuthenticationGSS",
    8: "AuthenticationGSSContinue",
    9: "AuthenticationSSPI",
    10: "AuthenticationSASL",
    11: "AuthenticationSASLContinue",
    12: "AuthenticationSASLFinal",
}

_TX_STATUSES = frozenset("IET")


class ProtocolError(ValueError):
    """Raised when a wire frame cannot be decoded."""


class _Cursor:
    """Bounds-checked reader over a single frame payload."""

    __slots__ = ("buf", "pos", "ctx")

    def __init__(self, buf: bytes, ctx: str):
        self.buf = buf
        self.pos = 0
        self.ctx = ctx

    def remaining(self) -> int:
        return len(self.buf) - self.pos

    def take(self, n: int, what: str = "field") -> bytes:
        if n < 0 or self.pos + n > len(self.buf):
            raise ProtocolError(f"{self.ctx}: truncated {what}")
        out = self.buf[self.pos : self.pos + n]
        self.pos += n
        return out

    def u8(self) -> int:
        return self.take(1, "byte")[0]

    def i16(self) -> int:
        return struct.unpack(">h", self.take(2, "int16"))[0]

    def u16(self) -> int:
        return struct.unpack(">H", self.take(2, "uint16"))[0]

    def i32(self) -> int:
        return struct.unpack(">i", self.take(4, "int32"))[0]

    def u32(self) -> int:
        return struct.unpack(">I", self.take(4, "uint32"))[0]

    def cstr(self, what: str = "string") -> str:
        end = self.buf.find(b"\x00", self.pos)
        if end < 0:
            raise ProtocolError(f"{self.ctx}: unterminated {what}")
        text = self.buf[self.pos : end].decode("utf-8", errors="replace")
        self.pos = end + 1
        return text

    def done(self):
        if self.pos != len(self.buf):
            raise ProtocolError(
                f"{self.ctx}: {len(self.buf) - self.pos} trailing byte(s) in frame"
            )


def _format_name(code: int) -> str:
    if code == 0:
        return "text"
    if code == 1:
        return "binary"
    raise ProtocolError(f"invalid format code: {code}")


def _expand_formats(codes, count: int, ctx: str):
    """Apply the protocol's format-code broadcasting rules."""
    if not codes:
        return ["text"] * count
    if len(codes) == 1:
        return list(codes) * count
    if len(codes) != count:
        raise ProtocolError(
            f"{ctx}: {len(codes)} format code(s) for {count} item(s)"
        )
    return list(codes)


def _value_obj(fmt: str, raw):
    """Uniform column/parameter object with NULL and binary distinction."""
    if raw is None:
        return {"format": fmt, "is_null": True, "value": None, "value_hex": None}
    if fmt == "text":
        return {
            "format": "text",
            "is_null": False,
            "value": raw.decode("utf-8", errors="replace"),
            "value_hex": None,
        }
    return {"format": "binary", "is_null": False, "value": None, "value_hex": raw.hex()}


def _read_fields(cur: _Cursor) -> dict:
    """Decode an ErrorResponse/NoticeResponse field sequence."""
    fields = {}
    while True:
        code = cur.u8()
        if code == 0:
            break
        fields[chr(code)] = cur.cstr("error field")
    cur.done()
    return fields


def _looks_like_frame(raw: bytes, off: int) -> bool:
    """Heuristic: does raw[off:] start with a regular typed frame?"""
    if len(raw) - off < 5:
        return False
    length = struct.unpack_from(">i", raw, off + 1)[0]
    return 4 <= length <= MAX_FRAME_LENGTH and off + 1 + length <= len(raw)


class _SessionAuditor:
    """Stateful bidirectional dissector for one captured session."""

    def __init__(self):
        self.messages = []
        self.summary = {
            "protocol_version": None,
            "startup_params": {},
            "ssl_requested": False,
            "cancel_request": None,
            "auth_methods": [],
            "backend_pid": None,
            "tx_status": None,
            "query_count": 0,
            "error_codes": [],
        }
        self.started = False          # StartupMessage seen
        self.pending_enc = None       # "ssl" | "gss" awaiting server verdict
        self.auth_expect = None       # expected frontend 'p' payload kind
        self.portal_formats = {}      # portal -> result format codes
        self.row_formats = None       # formats from latest RowDescription
        self.exec_formats = None      # result formats of latest Execute

    # -- stream drivers -------------------------------------------------

    def feed(self, direction: str, raw: bytes):
        off = 0
        while off < len(raw):
            if direction == "F" and not self.started:
                off = self._frontend_startup_frame(raw, off)
                continue
            if (
                direction == "B"
                and not self.started
                and raw[off] in b"SNG"
                and not _looks_like_frame(raw, off)
            ):
                self._encryption_response(chr(raw[off]))
                off += 1
                continue
            off = self._typed_frame(direction, raw, off)

    def _typed_frame(self, direction: str, raw: bytes, off: int) -> int:
        if len(raw) - off < 5:
            raise ProtocolError("truncated frame header")
        mtype = chr(raw[off])
        length = struct.unpack_from(">i", raw, off + 1)[0]
        if length < 4:
            raise ProtocolError(f"invalid frame length: {length}")
        if length > MAX_FRAME_LENGTH:
            raise ProtocolError(f"frame length {length} exceeds protocol maximum")
        if off + 1 + length > len(raw):
            raise ProtocolError(
                f"truncated {mtype!r} frame: need {1 + length} byte(s), "
                f"have {len(raw) - off}"
            )
        payload = raw[off + 5 : off + 1 + length]
        if direction == "F":
            handler = self._FRONTEND.get(mtype)
            if handler is None:
                raise ProtocolError(f"unsupported frontend message: {mtype!r}")
        else:
            handler = self._BACKEND.get(mtype)
            if handler is None:
                raise ProtocolError(f"unsupported backend message: {mtype!r}")
        msg = handler(self, _Cursor(payload, mtype))
        record = {"dir": direction}
        record.update(msg)
        self.messages.append(record)
        return off + 1 + length

    # -- startup phase --------------------------------------------------

    def _frontend_startup_frame(self, raw: bytes, off: int) -> int:
        if len(raw) - off < 8:
            raise ProtocolError("truncated startup frame header")
        length, code = struct.unpack_from(">iI", raw, off)
        if length < 8:
            raise ProtocolError(f"invalid startup frame length: {length}")
        if length > MAX_FRAME_LENGTH:
            raise ProtocolError(f"startup frame length {length} exceeds maximum")
        if off + length > len(raw):
            raise ProtocolError(
                f"truncated startup frame: need {length} byte(s), have {len(raw) - off}"
            )
        body = raw[off + 8 : off + length]
        if code == _SSL_REQUEST_CODE:
            if length != 8:
                raise ProtocolError("SSLRequest must be exactly 8 bytes")
            self.summary["ssl_requested"] = True
            self.pending_enc = "ssl"
            self.messages.append({"dir": "F", "type": "SSLRequest"})
        elif code == _GSSENC_REQUEST_CODE:
            if length != 8:
                raise ProtocolError("GSSENCRequest must be exactly 8 bytes")
            self.pending_enc = "gss"
            self.messages.append({"dir": "F", "type": "GSSENCRequest"})
        elif code == _CANCEL_REQUEST_CODE:
            if length != 16:
                raise ProtocolError("CancelRequest must be exactly 16 bytes")
            pid, secret = struct.unpack(">iI", body)
            record = {"pid": pid, "secret_key_hex": f"{secret:08x}"}
            self.summary["cancel_request"] = dict(record)
            msg = {"dir": "F", "type": "CancelRequest"}
            msg.update(record)
            self.messages.append(msg)
        else:
            version = f"{code >> 16}.{code & 0xFFFF}"
            params = self._parse_startup_params(body)
            self.started = True
            self.pending_enc = None
            self.summary["protocol_version"] = version
            self.summary["startup_params"] = dict(params)
            self.messages.append(
                {"dir": "F", "type": "StartupMessage", "version": version, "params": params}
            )
        return off + length

    @staticmethod
    def _parse_startup_params(body: bytes) -> dict:
        if not body or not body.endswith(b"\x00"):
            raise ProtocolError("StartupMessage: missing terminator")
        rest = body[:-1]  # strip the closing terminator byte
        if not rest:
            return {}
        if not rest.endswith(b"\x00"):
            raise ProtocolError("StartupMessage: unterminated parameter value")
        parts = rest[:-1].split(b"\x00")
        if len(parts) % 2 != 0:
            raise ProtocolError("StartupMessage: parameter without value")
        params = {}
        for i in range(0, len(parts), 2):
            key = parts[i].decode("utf-8", errors="replace")
            if not key:
                raise ProtocolError("StartupMessage: empty parameter name")
            params[key] = parts[i + 1].decode("utf-8", errors="replace")
        return params

    def _encryption_response(self, byte: str):
        kind = self.pending_enc or ("gss" if byte == "G" else "ssl")
        mtype = "GSSENCResponse" if kind == "gss" else "SSLResponse"
        self.messages.append({"dir": "B", "type": mtype, "accepted": byte != "N"})
        self.pending_enc = None

    # -- frontend messages ----------------------------------------------

    def _f_query(self, cur):
        sql = cur.cstr("query string")
        cur.done()
        self.summary["query_count"] += 1
        return {"type": "Query", "sql": sql}

    def _f_parse(self, cur):
        name = cur.cstr("statement name")
        sql = cur.cstr("query string")
        oids = [cur.u32() for _ in range(cur.u16())]
        cur.done()
        return {"type": "Parse", "name": name, "sql": sql, "param_type_oids": oids}

    def _f_bind(self, cur):
        portal = cur.cstr("portal name")
        statement = cur.cstr("statement name")
        param_fmts = [_format_name(cur.u16()) for _ in range(cur.u16())]
        count = cur.u16()
        raws = []
        for _ in range(count):
            size = cur.i32()
            if size == -1:
                raws.append(None)
            elif size < -1:
                raise ProtocolError("Bind: invalid parameter length")
            else:
                raws.append(cur.take(size, "bind parameter"))
        fmts = _expand_formats(param_fmts, count, "Bind")
        result_fmts = [_format_name(cur.u16()) for _ in range(cur.u16())]
        cur.done()
        self.portal_formats[portal] = result_fmts
        return {
            "type": "Bind",
            "portal": portal,
            "statement": statement,
            "params": [_value_obj(f, r) for f, r in zip(fmts, raws)],
            "result_formats": result_fmts,
        }

    def _f_execute(self, cur):
        portal = cur.cstr("portal name")
        max_rows = cur.i32()
        cur.done()
        self.summary["query_count"] += 1
        self.exec_formats = self.portal_formats.get(portal)
        self.row_formats = None
        return {"type": "Execute", "portal": portal, "max_rows": max_rows}

    def _f_describe(self, cur):
        kind = chr(cur.u8())
        if kind not in ("S", "P"):
            raise ProtocolError(f"Describe: invalid target kind {kind!r}")
        name = cur.cstr("describe target")
        cur.done()
        return {"type": "Describe", "kind": kind, "name": name}

    def _f_close(self, cur):
        kind = chr(cur.u8())
        if kind not in ("S", "P"):
            raise ProtocolError(f"Close: invalid target kind {kind!r}")
        name = cur.cstr("close target")
        cur.done()
        return {"type": "Close", "kind": kind, "name": name}

    def _f_sync(self, cur):
        cur.done()
        self.row_formats = None
        self.exec_formats = None
        return {"type": "Sync"}

    def _f_flush(self, cur):
        cur.done()
        return {"type": "Flush"}

    def _f_terminate(self, cur):
        cur.done()
        return {"type": "Terminate"}

    def _f_copy_data(self, cur):
        data = cur.take(cur.remaining(), "copy data")
        return {"type": "CopyData", "data_hex": data.hex()}

    def _f_copy_done(self, cur):
        cur.done()
        return {"type": "CopyDone"}

    def _f_copy_fail(self, cur):
        message = cur.cstr("copy fail message")
        cur.done()
        return {"type": "CopyFail", "message": message}

    def _f_function_call(self, cur):
        oid = cur.u32()
        arg_fmts = [_format_name(cur.u16()) for _ in range(cur.u16())]
        count = cur.u16()
        raws = []
        for _ in range(count):
            size = cur.i32()
            if size == -1:
                raws.append(None)
            elif size < -1:
                raise ProtocolError("FunctionCall: invalid argument length")
            else:
                raws.append(cur.take(size, "function argument"))
        fmts = _expand_formats(arg_fmts, count, "FunctionCall")
        result_format = _format_name(cur.u16())
        cur.done()
        return {
            "type": "FunctionCall",
            "function_oid": oid,
            "args": [_value_obj(f, r) for f, r in zip(fmts, raws)],
            "result_format": result_format,
        }

    def _f_auth_response(self, cur):
        expect = self.auth_expect
        if expect == "sasl_initial":
            mechanism = cur.cstr("SASL mechanism")
            size = cur.i32()
            data = None if size == -1 else cur.take(size, "SASL initial response")
            cur.done()
            self.auth_expect = "sasl_response"
            return {
                "type": "SASLInitialResponse",
                "mechanism": mechanism,
                "data": None if data is None else data.decode("utf-8", errors="replace"),
            }
        if expect == "sasl_response":
            data = cur.take(cur.remaining(), "SASL response")
            return {"type": "SASLResponse", "data": data.decode("utf-8", errors="replace")}
        if expect == "gss":
            data = cur.take(cur.remaining(), "GSS response")
            return {"type": "GSSResponse", "data_hex": data.hex()}
        password = cur.cstr("password")
        cur.done()
        return {"type": "PasswordMessage", "password": password}

    # -- backend messages -----------------------------------------------

    def _b_authentication(self, cur):
        code = cur.i32()
        name = _AUTH_NAMES.get(code)
        if name is None:
            raise ProtocolError(f"unsupported authentication request code: {code}")
        msg = {"type": name}
        if code == 5:
            msg["salt_hex"] = cur.take(4, "MD5 salt").hex()
        elif code == 8:
            msg["data_hex"] = cur.take(cur.remaining(), "GSS data").hex()
        elif code == 10:
            mechanisms = []
            while True:
                mech = cur.cstr("SASL mechanism")
                if not mech:
                    break
                mechanisms.append(mech)
            msg["mechanisms"] = mechanisms
        elif code in (11, 12):
            data = cur.take(cur.remaining(), "SASL data")
            msg["data"] = data.decode("utf-8", errors="replace")
        cur.done()
        self.summary["auth_methods"].append(name)
        if code == 10:
            self.auth_expect = "sasl_initial"
        elif code == 11:
            self.auth_expect = "sasl_response"
        elif code in (3, 5):
            self.auth_expect = "password"
        elif code in (7, 8):
            self.auth_expect = "gss"
        elif code == 0:
            self.auth_expect = None
        return msg

    def _b_parameter_status(self, cur):
        name = cur.cstr("parameter name")
        value = cur.cstr("parameter value")
        cur.done()
        return {"type": "ParameterStatus", "name": name, "value": value}

    def _b_backend_key_data(self, cur):
        pid = cur.i32()
        secret = cur.u32()
        cur.done()
        self.summary["backend_pid"] = pid
        return {"type": "BackendKeyData", "pid": pid, "secret_key_hex": f"{secret:08x}"}

    def _b_ready_for_query(self, cur):
        status = chr(cur.u8())
        cur.done()
        if status not in _TX_STATUSES:
            raise ProtocolError(f"ReadyForQuery: invalid transaction status {status!r}")
        self.summary["tx_status"] = status
        self.row_formats = None
        self.exec_formats = None
        return {"type": "ReadyForQuery", "tx_status": status}

    def _b_row_description(self, cur):
        fields = []
        for _ in range(cur.u16()):
            fields.append(
                {
                    "name": cur.cstr("column name"),
                    "table_oid": cur.u32(),
                    "column_attnum": cur.i16(),
                    "type_oid": cur.u32(),
                    "type_size": cur.i16(),
                    "type_modifier": cur.i32(),
                    "format": _format_name(cur.u16()),
                }
            )
        cur.done()
        self.row_formats = [f["format"] for f in fields]
        return {"type": "RowDescription", "fields": fields}

    def _b_data_row(self, cur):
        count = cur.u16()
        raws = []
        for _ in range(count):
            size = cur.i32()
            if size == -1:
                raws.append(None)
            elif size < -1:
                raise ProtocolError("DataRow: invalid column length")
            else:
                raws.append(cur.take(size, "column value"))
        cur.done()
        formats = self.row_formats if self.row_formats is not None else self.exec_formats
        fmts = _expand_formats(formats or [], count, "DataRow")
        return {
            "type": "DataRow",
            "columns": [_value_obj(f, r) for f, r in zip(fmts, raws)],
        }

    def _b_command_complete(self, cur):
        tag = cur.cstr("command tag")
        cur.done()
        return {"type": "CommandComplete", "tag": tag}

    def _b_error_response(self, cur):
        fields = _read_fields(cur)
        if "C" in fields:
            self.summary["error_codes"].append(fields["C"])
        return {"type": "ErrorResponse", "fields": fields}

    def _b_notice_response(self, cur):
        return {"type": "NoticeResponse", "fields": _read_fields(cur)}

    def _b_empty_query(self, cur):
        cur.done()
        return {"type": "EmptyQueryResponse"}

    @staticmethod
    def _b_simple(mtype):
        def handler(self, cur):
            cur.done()
            return {"type": mtype}

        return handler

    def _b_parameter_description(self, cur):
        oids = [cur.u32() for _ in range(cur.u16())]
        cur.done()
        return {"type": "ParameterDescription", "type_oids": oids}

    def _b_notification(self, cur):
        pid = cur.i32()
        channel = cur.cstr("channel")
        payload = cur.cstr("payload")
        cur.done()
        return {
            "type": "NotificationResponse",
            "pid": pid,
            "channel": channel,
            "payload": payload,
        }

    @staticmethod
    def _b_copy_response(mtype):
        def handler(self, cur):
            fmt = _format_name(cur.u8())
            columns = [_format_name(cur.u16()) for _ in range(cur.u16())]
            cur.done()
            return {"type": mtype, "format": fmt, "column_formats": columns}

        return handler

    def _b_copy_data(self, cur):
        data = cur.take(cur.remaining(), "copy data")
        return {"type": "CopyData", "data_hex": data.hex()}

    def _b_copy_done(self, cur):
        cur.done()
        return {"type": "CopyDone"}

    def _b_negotiate_version(self, cur):
        minor = cur.i32()
        options = [cur.cstr("protocol option") for _ in range(cur.i32())]
        cur.done()
        return {
            "type": "NegotiateProtocolVersion",
            "version": f"3.{minor}",
            "unsupported_options": options,
        }

    def _b_function_call_response(self, cur):
        size = cur.i32()
        if size == -1:
            data = None
        elif size < -1:
            raise ProtocolError("FunctionCallResponse: invalid result length")
        else:
            data = cur.take(size, "function result")
        cur.done()
        return {"type": "FunctionCallResponse", "data_hex": None if data is None else data.hex()}


def _build_dispatch():
    _SessionAuditor._FRONTEND = {
        "Q": _SessionAuditor._f_query,
        "P": _SessionAuditor._f_parse,
        "B": _SessionAuditor._f_bind,
        "E": _SessionAuditor._f_execute,
        "D": _SessionAuditor._f_describe,
        "C": _SessionAuditor._f_close,
        "S": _SessionAuditor._f_sync,
        "H": _SessionAuditor._f_flush,
        "X": _SessionAuditor._f_terminate,
        "F": _SessionAuditor._f_function_call,
        "d": _SessionAuditor._f_copy_data,
        "c": _SessionAuditor._f_copy_done,
        "f": _SessionAuditor._f_copy_fail,
        "p": _SessionAuditor._f_auth_response,
    }
    _SessionAuditor._BACKEND = {
        "R": _SessionAuditor._b_authentication,
        "S": _SessionAuditor._b_parameter_status,
        "K": _SessionAuditor._b_backend_key_data,
        "Z": _SessionAuditor._b_ready_for_query,
        "T": _SessionAuditor._b_row_description,
        "D": _SessionAuditor._b_data_row,
        "C": _SessionAuditor._b_command_complete,
        "E": _SessionAuditor._b_error_response,
        "N": _SessionAuditor._b_notice_response,
        "I": _SessionAuditor._b_empty_query,
        "1": _SessionAuditor._b_simple("ParseComplete"),
        "2": _SessionAuditor._b_simple("BindComplete"),
        "3": _SessionAuditor._b_simple("CloseComplete"),
        "s": _SessionAuditor._b_simple("PortalSuspended"),
        "n": _SessionAuditor._b_simple("NoData"),
        "t": _SessionAuditor._b_parameter_description,
        "A": _SessionAuditor._b_notification,
        "G": _SessionAuditor._b_copy_response("CopyInResponse"),
        "H": _SessionAuditor._b_copy_response("CopyOutResponse"),
        "W": _SessionAuditor._b_copy_response("CopyBothResponse"),
        "d": _SessionAuditor._b_copy_data,
        "c": _SessionAuditor._b_copy_done,
        "v": _SessionAuditor._b_negotiate_version,
        "V": _SessionAuditor._b_function_call_response,
    }


_build_dispatch()


def _segment_bytes(seg: dict) -> bytes:
    if "hex" in seg:
        try:
            return bytes.fromhex(seg["hex"])
        except (TypeError, ValueError) as exc:
            raise ProtocolError(f"invalid hex segment: {exc}") from exc
    if "b64" in seg:
        try:
            return base64.b64decode(seg["b64"], validate=True)
        except (TypeError, ValueError) as exc:
            raise ProtocolError(f"invalid base64 segment: {exc}") from exc
    raise ProtocolError("segment must carry hex or b64 payload")


def inspect_session(spec: dict, fallback_name: str = "session") -> dict:
    """Decode one captured session and return its audit record."""
    name = spec.get("name") if isinstance(spec, dict) else None
    name = name or fallback_name
    auditor = _SessionAuditor()
    try:
        if not isinstance(spec, dict) or not isinstance(spec.get("segments"), list) or not spec["segments"]:
            raise ProtocolError("session must contain non-empty segments list")
        for seg in spec["segments"]:
            if not isinstance(seg, dict):
                raise ProtocolError("segment must be an object")
            direction = seg.get("dir")
            if direction not in ("F", "B"):
                raise ProtocolError(f"invalid segment direction: {direction!r}")
            auditor.feed(direction, _segment_bytes(seg))
        return {
            "name": name,
            "valid": True,
            "error": None,
            "summary": auditor.summary,
            "messages": auditor.messages,
        }
    except Exception as exc:
        return {
            "name": name,
            "valid": False,
            "error": str(exc),
            "summary": auditor.summary,
            "messages": [],
        }
