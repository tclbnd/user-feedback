"""HTTP/2 stream lifecycle and flow-control replay (RFC 9113)."""

MAX_WINDOW = 2 ** 31 - 1
DEFAULT_WINDOW = 65535
FRAME_TYPES = ("HEADERS", "DATA", "PUSH_PROMISE", "RST_STREAM", "WINDOW_UPDATE", "SETTINGS", "GOAWAY")


class H2Error(ValueError):
    """Input document does not follow the case schema."""


class StreamError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class ConnectionFailure(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------- schema

def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _int_field(obj, key, lo, hi=None, default=None, required=False):
    if key not in obj or obj[key] is None and not required:
        if required:
            raise H2Error(f"{key} is required")
        return default
    value = obj[key]
    if not _is_int(value) or value < lo or (hi is not None and value > hi):
        raise H2Error(f"{key} must be an integer in range")
    return value


def _settings(obj, label):
    if obj is None:
        obj = {}
    if not isinstance(obj, dict):
        raise H2Error(f"settings.{label} must be an object")
    return {
        "initial_window_size": _int_field(obj, "initial_window_size", 0, MAX_WINDOW, DEFAULT_WINDOW),
        "max_concurrent_streams": _int_field(obj, "max_concurrent_streams", 0, None, None),
    }


def _frame(raw, index):
    if not isinstance(raw, dict):
        raise H2Error(f"frames[{index}] must be an object")
    direction = raw.get("dir")
    ftype = raw.get("type")
    if direction not in ("send", "recv"):
        raise H2Error(f"frames[{index}].dir must be send or recv")
    if ftype not in FRAME_TYPES:
        raise H2Error(f"frames[{index}].type is not supported")
    frame = {"dir": direction, "type": ftype, "stream": _int_field(raw, "stream", 0, MAX_WINDOW, required=True)}
    end_stream = raw.get("end_stream", False)
    if not isinstance(end_stream, bool):
        raise H2Error(f"frames[{index}].end_stream must be a boolean")
    frame["end_stream"] = end_stream
    if ftype == "DATA":
        frame["length"] = _int_field(raw, "length", 0, None, 0)
        frame["padding"] = _int_field(raw, "padding", 0, 255, None)
    elif ftype == "WINDOW_UPDATE":
        frame["increment"] = _int_field(raw, "increment", 0, MAX_WINDOW, required=True)
    elif ftype == "PUSH_PROMISE":
        frame["promised_stream"] = _int_field(raw, "promised_stream", 1, MAX_WINDOW, required=True)
    elif ftype == "GOAWAY":
        frame["last_stream_id"] = _int_field(raw, "last_stream_id", 0, MAX_WINDOW, required=True)
    elif ftype == "SETTINGS":
        frame["initial_window_size"] = _int_field(raw, "initial_window_size", 0, None, None)
        frame["max_concurrent_streams"] = _int_field(raw, "max_concurrent_streams", 0, None, None)
    return frame


# ---------------------------------------------------------------- model

class Stream:
    __slots__ = ("id", "state", "send_window", "recv_window")

    def __init__(self, sid, state, send_window, recv_window):
        self.id = sid
        self.state = state
        self.send_window = send_window
        self.recv_window = recv_window

    def as_dict(self):
        return {"id": self.id, "state": self.state, "send_window": self.send_window, "recv_window": self.recv_window}


def initiator(sid):
    return "client" if sid % 2 else "server"


class Connection:
    def __init__(self, role, local, peer):
        self.role = role
        self.peer_role = "server" if role == "client" else "client"
        self.settings = {"local": local, "peer": peer}
        self.send_window = DEFAULT_WINDOW
        self.recv_window = DEFAULT_WINDOW
        self.streams = {}
        self.max_id = {"client": 0, "server": 0}
        self.goaway = {"client": None, "server": None}
        self.error_code = None

    # -- helpers
    def sender(self, direction):
        return self.role if direction == "send" else self.peer_role

    def state_of(self, sid):
        stream = self.streams.get(sid)
        if stream is not None:
            return stream.state
        # RFC 9113 5.1.1: use of a new, higher stream ID implicitly closes
        # every lower-numbered stream of the same initiator that is still idle.
        if sid <= self.max_id[initiator(sid)]:
            return "closed"
        return "idle"

    def limit_for(self, role):
        owner = "peer" if role == self.role else "local"
        return self.settings[owner]["max_concurrent_streams"]

    def active_count(self, role):
        active = ("open", "half_closed_local", "half_closed_remote")
        return sum(1 for s in self.streams.values() if s.state in active and initiator(s.id) == role)

    def new_stream(self, sid, state):
        stream = Stream(sid, state, self.settings["peer"]["initial_window_size"],
                        self.settings["local"]["initial_window_size"])
        self.streams[sid] = stream
        self.max_id[initiator(sid)] = sid
        return stream

    def refuse(self, stream):
        stream.state = "closed"
        raise StreamError("REFUSED_STREAM")

    def admit(self, stream, role):
        limit = self.limit_for(role)
        if limit is not None and self.active_count(role) >= limit:
            self.refuse(stream)

    def reset(self, sid, code):
        stream = self.streams.get(sid)
        if stream is not None:
            stream.state = "closed"
        raise StreamError(code)

    # -- frame handlers
    def on_headers(self, f):
        sid, sender, es = f["stream"], self.sender(f["dir"]), f["end_stream"]
        if sid == 0:
            raise ConnectionFailure("PROTOCOL_ERROR")
        stream = self.streams.get(sid)
        if stream is None:
            if self.state_of(sid) == "closed":
                # The identifier was implicitly closed by a higher one from the
                # same initiator (RFC 9113 5.1.1). Trying to establish a stream
                # with it is an unexpected stream identifier.
                raise ConnectionFailure("PROTOCOL_ERROR")
            if sender != "client" or initiator(sid) != "client":
                raise ConnectionFailure("PROTOCOL_ERROR")
            stream = self.new_stream(sid, "idle")
            last = self.goaway[sender]
            if last is not None and sid > last:
                self.refuse(stream)
            self.admit(stream, sender)
            stream.state = "open"
            self._end(stream, f["dir"], es)
            return
        local_side = f["dir"] == "send"
        own_reserved = "reserved_local" if local_side else "reserved_remote"
        other_reserved = "reserved_remote" if local_side else "reserved_local"
        closed_side = "half_closed_local" if local_side else "half_closed_remote"
        if stream.state == other_reserved:
            raise ConnectionFailure("PROTOCOL_ERROR")
        if stream.state == own_reserved:
            # README: a reserved stream entering a half-closed state is
            # subject to the concurrency limit, refused as REFUSED_STREAM.
            self.admit(stream, initiator(sid))
            stream.state = "half_closed_remote" if local_side else "half_closed_local"
            if es:
                stream.state = "closed"
            return
        if stream.state in (closed_side, "closed"):
            self.reset(sid, "STREAM_CLOSED")
        self._end(stream, f["dir"], es)

    def _end(self, stream, direction, es):
        if not es:
            return
        if direction == "send":
            stream.state = "half_closed_local" if stream.state == "open" else "closed"
        else:
            stream.state = "half_closed_remote" if stream.state == "open" else "closed"

    def on_data(self, f):
        sid = f["stream"]
        if sid == 0:
            raise ConnectionFailure("PROTOCOL_ERROR")
        # RFC 9113 6.9.1: the entire DATA payload counts, including the Pad
        # Length octet and the padding itself when PADDED is set.
        size = f["length"] + (f["padding"] + 1 if f["padding"] is not None else 0)
        attr = "send_window" if f["dir"] == "send" else "recv_window"
        if size > getattr(self, attr):
            raise ConnectionFailure("FLOW_CONTROL_ERROR")
        setattr(self, attr, getattr(self, attr) - size)
        state = self.state_of(sid)
        if state in ("idle", "reserved_local", "reserved_remote"):
            raise ConnectionFailure("PROTOCOL_ERROR")
        closed_side = "half_closed_local" if f["dir"] == "send" else "half_closed_remote"
        if state in (closed_side, "closed"):
            self.reset(sid, "STREAM_CLOSED")
        stream = self.streams[sid]
        if size > getattr(stream, attr):
            self.reset(sid, "FLOW_CONTROL_ERROR")
        setattr(stream, attr, getattr(stream, attr) - size)
        self._end(stream, f["dir"], f["end_stream"])

    def on_window_update(self, f):
        sid, inc = f["stream"], f["increment"]
        attr = "send_window" if f["dir"] == "recv" else "recv_window"
        if sid == 0:
            if inc == 0:
                raise ConnectionFailure("PROTOCOL_ERROR")
            if getattr(self, attr) + inc > MAX_WINDOW:
                raise ConnectionFailure("FLOW_CONTROL_ERROR")
            setattr(self, attr, getattr(self, attr) + inc)
            return
        state = self.state_of(sid)
        if state == "idle":
            raise ConnectionFailure("PROTOCOL_ERROR")
        if state == "closed":
            return
        if inc == 0:
            self.reset(sid, "PROTOCOL_ERROR")
        stream = self.streams[sid]
        if getattr(stream, attr) + inc > MAX_WINDOW:
            self.reset(sid, "FLOW_CONTROL_ERROR")
        setattr(stream, attr, getattr(stream, attr) + inc)

    def on_rst_stream(self, f):
        sid = f["stream"]
        if sid == 0 or self.state_of(sid) == "idle":
            raise ConnectionFailure("PROTOCOL_ERROR")
        stream = self.streams.get(sid)
        if stream is not None:
            stream.state = "closed"

    def on_settings(self, f):
        if f["stream"] != 0:
            raise ConnectionFailure("PROTOCOL_ERROR")
        owner = "peer" if f["dir"] == "recv" else "local"
        attr = "send_window" if owner == "peer" else "recv_window"
        target = self.settings[owner]
        size = f["initial_window_size"]
        if size is not None:
            if size > MAX_WINDOW:
                raise ConnectionFailure("FLOW_CONTROL_ERROR")
            delta = size - target["initial_window_size"]
            live = [s for s in self.streams.values() if s.state != "closed"]
            if any(getattr(s, attr) + delta > MAX_WINDOW for s in live):
                raise ConnectionFailure("FLOW_CONTROL_ERROR")
            for s in live:
                setattr(s, attr, getattr(s, attr) + delta)
            # RFC 9113 6.9.2: SETTINGS_INITIAL_WINDOW_SIZE only affects
            # stream-level windows; the connection-level window is unchanged.
            target["initial_window_size"] = size
        if f["max_concurrent_streams"] is not None:
            target["max_concurrent_streams"] = f["max_concurrent_streams"]

    def on_goaway(self, f):
        if f["stream"] != 0:
            raise ConnectionFailure("PROTOCOL_ERROR")
        receiver = self.role if f["dir"] == "recv" else self.peer_role
        last = f["last_stream_id"]
        if self.goaway[receiver] is not None:
            last = min(last, self.goaway[receiver])
        self.goaway[receiver] = last
        for s in self.streams.values():
            if initiator(s.id) == receiver and s.id > last:
                s.state = "closed"

    def on_push_promise(self, f):
        sid, promised = f["stream"], f["promised_stream"]
        if self.sender(f["dir"]) != "server" or sid == 0:
            raise ConnectionFailure("PROTOCOL_ERROR")
        # RFC 9113 6.6: PUSH_PROMISE rides on a peer-initiated stream that the
        # server may still send on. For the server the peer is the client, so
        # the associated stream is client-initiated (odd).
        if initiator(sid) != "client":
            raise ConnectionFailure("PROTOCOL_ERROR")
        sendable = ("open", "half_closed_remote") if f["dir"] == "send" else ("open", "half_closed_local")
        if self.state_of(sid) not in sendable:
            raise ConnectionFailure("PROTOCOL_ERROR")
        if initiator(promised) != "server" or promised in self.streams or promised <= self.max_id["server"]:
            raise ConnectionFailure("PROTOCOL_ERROR")
        stream = self.new_stream(promised, "reserved_local" if f["dir"] == "send" else "reserved_remote")
        last = self.goaway["server"]
        if last is not None and promised > last:
            self.refuse(stream)

    HANDLERS = {
        "HEADERS": on_headers, "DATA": on_data, "WINDOW_UPDATE": on_window_update, "RST_STREAM": on_rst_stream,
        "SETTINGS": on_settings, "GOAWAY": on_goaway, "PUSH_PROMISE": on_push_promise,
    }

    def process(self, index, f):
        row = {"index": index, "status": "accepted", "error_code": None, "stream_state": None}
        if self.error_code is not None:
            row["status"] = "ignored"
            return row
        try:
            self.HANDLERS[f["type"]](self, f)
        except StreamError as exc:
            row.update(status="stream_error", error_code=exc.code)
        except ConnectionFailure as exc:
            row.update(status="connection_error", error_code=exc.code)
            self.error_code = exc.code
        sid = f["promised_stream"] if f["type"] == "PUSH_PROMISE" else f["stream"]
        if sid != 0 and f["type"] not in ("SETTINGS", "GOAWAY"):
            row["stream_state"] = self.state_of(sid)
        return row


def evaluate_case(payload):
    if not isinstance(payload, dict):
        raise H2Error("case must be an object")
    name = payload.get("name")
    frames = payload.get("frames")
    role = payload.get("role", "client")
    settings = payload.get("settings", {})
    if not isinstance(name, str) or not name:
        raise H2Error("name must be a non-empty string")
    if role not in ("client", "server"):
        raise H2Error("role must be client or server")
    if settings is None:
        settings = {}
    if not isinstance(settings, dict):
        raise H2Error("settings must be an object")
    if not isinstance(frames, list) or not frames:
        raise H2Error("frames must be a non-empty list")
    parsed = [_frame(raw, i) for i, raw in enumerate(frames)]
    conn = Connection(role, _settings(settings.get("local"), "local"), _settings(settings.get("peer"), "peer"))
    results = [conn.process(i, f) for i, f in enumerate(parsed)]
    return {
        "name": name, "valid": True, "error": None, "results": results,
        "streams": [conn.streams[k].as_dict() for k in sorted(conn.streams)],
        "connection": {"send_window": conn.send_window, "recv_window": conn.recv_window, "error_code": conn.error_code},
    }
