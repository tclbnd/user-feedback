"""Replay channel events for an SSH connection."""

MAX_U32 = 2 ** 32 - 1
DEFAULT_MAX_CHANNELS = 4
OPS = (
    "open", "confirm", "failure", "send_data", "recv_data", "send_adjust",
    "recv_adjust", "send_eof", "recv_eof", "send_close", "recv_close",
)


class ChannelError(ValueError):
    """Invalid input document."""


def validate(doc):
    if not isinstance(doc, dict) or not doc.get("name"):
        raise ChannelError("expected a named case")
    events = doc.get("events")
    if not isinstance(events, list) or not events:
        raise ChannelError("expected a non-empty events list")
    return doc["name"], doc.get("max_channels", DEFAULT_MAX_CHANNELS), events


class Channel:
    def __init__(self, cid, window):
        self.id = cid
        self.peer_id = None
        self.recv_window = window
        self.send_window = None
        self.local_eof = self.remote_eof = False
        self.local_close = self.remote_close = False

    @property
    def opening(self):
        return self.peer_id is None

    @property
    def state(self):
        return "opening" if self.opening else "open"

    def snapshot(self):
        return {"id": self.id, "state": self.state, "peer_id": self.peer_id,
                "send_window": self.send_window, "recv_window": self.recv_window,
                "local_eof": self.local_eof, "remote_eof": self.remote_eof}


class Mux:
    def __init__(self, max_channels):
        self.max_channels = max_channels
        self.next_id = 0
        self.channels = {}
        self.bytes_sent = self.bytes_received = 0

    def _allocate(self):
        if self.next_id >= self.max_channels:
            return None
        cid = self.next_id
        self.next_id += 1
        return cid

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
            self.channels[cid] = Channel(cid, ev["window"])
            return self._row(op, "OK", cid)
        cid = ev["channel"]
        channel = self.channels.get(cid)
        if channel is None:
            return self._row(op, "UNKNOWN_CHANNEL", cid)
        if op == "confirm":
            channel.peer_id = ev["sender"]
            channel.send_window = ev["window"]
        elif op == "failure":
            del self.channels[cid]
        elif channel.opening:
            return self._row(op, "NOT_OPEN", cid)
        elif op == "send_data":
            channel.send_window -= ev["length"]
            self.bytes_sent += ev["length"]
        elif op == "recv_data":
            channel.recv_window -= ev["length"]
            self.bytes_received += ev["length"]
        elif op == "send_adjust":
            channel.recv_window += ev["bytes"]
        elif op == "recv_adjust":
            channel.send_window += ev["bytes"]
        else:
            side = "local" if op.startswith("send_") else "remote"
            setattr(channel, f"{side}_{op.split('_')[1]}", True)
            if channel.local_close and channel.remote_close:
                del self.channels[cid]
        return self._row(op, "OK", cid)

    def snapshot(self):
        return [channel.snapshot() for channel in self.channels.values()]


def evaluate_case(doc):
    name, max_channels, events = validate(doc)
    mux = Mux(max_channels)
    results = [mux.apply(event) for event in events]
    totals = {"bytes_sent": mux.bytes_sent, "bytes_received": mux.bytes_received}
    return {"name": name, "valid": True, "error": None, "results": results,
            "channels": mux.snapshot(), "totals": totals}
