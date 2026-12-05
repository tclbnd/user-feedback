"""Replay channel events for an SSH connection.

The rules implemented here follow RFC 4254 section 5:

* 5.1 -- a channel exists locally once the open request is issued
  (``opening``) and is usable only after the peer confirms it (``open``).
  A failed open frees the local id again.
* 5.2 -- data must fit both the peer's maximum packet size and the send
  window advertised by the peer.  Window adjustments may never wrap the
  uint32 window, and a zero adjustment is invalid.
* 5.3 -- EOF ends one direction of the channel; close ends both.  A channel
  is released once both sides have sent close, and its id may be reused.
"""

MAX_U32 = 2 ** 32 - 1
DEFAULT_MAX_CHANNELS = 4
OPS = (
    "open", "confirm", "failure", "send_data", "recv_data", "send_adjust",
    "recv_adjust", "send_eof", "recv_eof", "send_close", "recv_close",
)


class ChannelError(ValueError):
    """Invalid input document."""


def _uint32(ev, field, minimum=0, optional=False):
    """Return a validated unsigned 32-bit field from an event."""
    if field not in ev or (optional and ev[field] is None):
        if optional:
            return None
        raise ChannelError(f"missing field: {field}")
    value = ev[field]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ChannelError(f"field {field} must be an integer")
    if not minimum <= value <= MAX_U32:
        raise ChannelError(f"field {field} is out of range")
    return value


def validate(doc):
    if not isinstance(doc, dict):
        raise ChannelError("expected an object document")
    name = doc.get("name")
    if not isinstance(name, str) or not name:
        raise ChannelError("expected a named case")
    events = doc.get("events")
    if not isinstance(events, list) or not events:
        raise ChannelError("expected a non-empty events list")
    max_channels = doc.get("max_channels", DEFAULT_MAX_CHANNELS)
    if (isinstance(max_channels, bool) or not isinstance(max_channels, int)
            or not 1 <= max_channels <= 256):
        raise ChannelError("max_channels must be an integer in 1..256")
    for event in events:
        if not isinstance(event, dict):
            raise ChannelError("expected an event object")
        op = event.get("op")
        if not isinstance(op, str) or op not in OPS:
            raise ChannelError(f"unknown event: {op}")
        if op == "open":
            _uint32(event, "window")
            _uint32(event, "max_packet", minimum=1)
            continue
        _uint32(event, "channel")
        if op == "confirm":
            _uint32(event, "sender")
            _uint32(event, "window")
            _uint32(event, "max_packet", minimum=1)
        elif op == "failure":
            reason = _uint32(event, "reason", minimum=1)
            if reason > 4:
                raise ChannelError("field reason is out of range")
        elif op in ("send_data", "recv_data"):
            _uint32(event, "length", minimum=1)
            _uint32(event, "ext", minimum=1, optional=True)
        elif op in ("send_adjust", "recv_adjust"):
            _uint32(event, "bytes")
    return name, max_channels, events


class Channel:
    def __init__(self, cid, window, max_packet):
        self.id = cid
        self.peer_id = None
        self.recv_window = window
        self.local_max_packet = max_packet
        self.send_window = None
        self.peer_max_packet = None
        self.local_eof = self.remote_eof = False
        self.local_close = self.remote_close = False

    @property
    def opening(self):
        return self.peer_id is None

    @property
    def state(self):
        if self.local_close:
            return "close_sent"
        if self.remote_close:
            return "close_received"
        return "opening" if self.opening else "open"

    def snapshot(self):
        return {"id": self.id, "state": self.state, "peer_id": self.peer_id,
                "send_window": self.send_window, "recv_window": self.recv_window,
                "local_eof": self.local_eof, "remote_eof": self.remote_eof}


class Mux:
    def __init__(self, max_channels):
        self.max_channels = max_channels
        self.channels = {}
        self.bytes_sent = self.bytes_received = 0

    def _allocate(self):
        # RFC 4254 only requires unique local ids; reuse the lowest free one
        # so a channel id is available again after failure or a completed
        # close (otherwise a long-lived connection slowly exhausts the range).
        for cid in range(self.max_channels):
            if cid not in self.channels:
                return cid
        return None

    def _row(self, op, code, cid):
        channel = self.channels.get(cid)
        return {"op": op, "ok": code == "OK", "code": code, "channel": cid,
                "send_window": channel.send_window if channel else None,
                "recv_window": channel.recv_window if channel else None}

    def apply(self, ev):
        op = ev["op"]
        if op not in OPS:
            raise ChannelError(f"unknown event: {op}")
        if op == "open":
            cid = self._allocate()
            if cid is None:
                return self._row(op, "RESOURCE_SHORTAGE", None)
            self.channels[cid] = Channel(cid, ev["window"], ev["max_packet"])
            return self._row(op, "OK", cid)
        cid = ev["channel"]
        channel = self.channels.get(cid)
        if channel is None:
            return self._row(op, "UNKNOWN_CHANNEL", cid)
        # 5.1: confirmation and failure only apply to a channel that is still
        # waiting for the peer's reply to our open request.
        if op == "confirm":
            if not channel.opening:
                return self._row(op, "PROTOCOL_ERROR", cid)
            channel.peer_id = ev["sender"]
            channel.send_window = ev["window"]
            channel.peer_max_packet = ev["max_packet"]
            return self._row(op, "OK", cid)
        if op == "failure":
            if not channel.opening:
                return self._row(op, "PROTOCOL_ERROR", cid)
            del self.channels[cid]
            return self._row(op, "OK", cid)
        if channel.opening:
            return self._row(op, "NOT_OPEN", cid)

        # EOF and CLOSE are terminal per direction.  Do not mutate any state
        # on a rejected event: the caller may retry or inspect the channel.
        if channel.local_close or channel.remote_close:
            if op == "send_close" and not channel.local_close:
                channel.local_close = True
                if channel.remote_close:
                    del self.channels[cid]
                return self._row(op, "OK", cid)
            if op == "recv_close" and not channel.remote_close:
                channel.remote_close = True
                if channel.local_close:
                    del self.channels[cid]
                return self._row(op, "OK", cid)
            return self._row(op, "CLOSED", cid)

        if op == "send_data":
            if channel.local_eof:
                return self._row(op, "EOF_SENT", cid)
            if ev["length"] > channel.peer_max_packet:
                return self._row(op, "PACKET_TOO_LARGE", cid)
            if ev["length"] > channel.send_window:
                return self._row(op, "WINDOW_EXCEEDED", cid)
            channel.send_window -= ev["length"]
            self.bytes_sent += ev["length"]
        elif op == "recv_data":
            if channel.remote_eof:
                return self._row(op, "PROTOCOL_ERROR", cid)
            if ev["length"] > channel.local_max_packet:
                return self._row(op, "PACKET_TOO_LARGE", cid)
            if ev["length"] > channel.recv_window:
                return self._row(op, "WINDOW_EXCEEDED", cid)
            channel.recv_window -= ev["length"]
            self.bytes_received += ev["length"]
        elif op == "send_adjust":
            if ev["bytes"] == 0:
                return self._row(op, "INVALID_ADJUST", cid)
            if channel.recv_window + ev["bytes"] > MAX_U32:
                return self._row(op, "WINDOW_OVERFLOW", cid)
            channel.recv_window += ev["bytes"]
        elif op == "recv_adjust":
            if ev["bytes"] == 0:
                return self._row(op, "INVALID_ADJUST", cid)
            if channel.send_window + ev["bytes"] > MAX_U32:
                return self._row(op, "WINDOW_OVERFLOW", cid)
            channel.send_window += ev["bytes"]
        elif op == "send_eof":
            if channel.local_eof:
                return self._row(op, "EOF_SENT", cid)
            channel.local_eof = True
        elif op == "recv_eof":
            if channel.remote_eof:
                return self._row(op, "PROTOCOL_ERROR", cid)
            channel.remote_eof = True
        elif op == "send_close":
            channel.local_close = True
        elif op == "recv_close":
            channel.remote_close = True
        if channel.local_close and channel.remote_close:
            del self.channels[cid]
        return self._row(op, "OK", cid)

    def snapshot(self):
        return [self.channels[cid].snapshot()
                for cid in sorted(self.channels)]


def evaluate_case(doc):
    name, max_channels, events = validate(doc)
    mux = Mux(max_channels)
    results = [mux.apply(event) for event in events]
    totals = {"bytes_sent": mux.bytes_sent, "bytes_received": mux.bytes_received}
    return {"name": name, "valid": True, "error": None, "results": results,
            "channels": mux.snapshot(), "totals": totals}
