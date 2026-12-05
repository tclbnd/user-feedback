"""RFC 9218 extensible priority scheduler replay for HTTP/3 request streams."""
DEFAULT_URGENCY = 3
DEFAULT_INCREMENTAL = False


class PriorityError(Exception):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code


def priority_from_field(value, strict=False):
    """Return a dict holding the parameters present in a Priority field value."""
    found = {}
    for part in value.split(","):
        part = part.strip().lower()
        if not part:
            continue
        key, _, raw = part.partition("=")
        if key == "u":
            found["urgency"] = min(7, max(0, int(raw)))
        elif key == "i":
            found["incremental"] = True
    return found


def _validate(payload):
    if not isinstance(payload, dict):
        raise PriorityError("SCHEMA_ERROR", "top level must be an object")
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        raise PriorityError("SCHEMA_ERROR", "name must be a non-empty string")
    events = payload.get("events")
    if not isinstance(events, list) or not events:
        raise PriorityError("SCHEMA_ERROR", "events must be a non-empty array")
    return name, events


class Scheduler:
    def __init__(self):
        self.streams = {}
        self.updates = {"applied": 0, "buffered": 0, "ignored": 0}

    def open(self, ev, tick):
        state = {"urgency": DEFAULT_URGENCY, "incremental": DEFAULT_INCREMENTAL, "left": ev["size"],
                 "opened_at": tick, "finished_at": None}
        state.update(priority_from_field(ev.get("priority", "")))
        self.streams[ev["stream"]] = state

    def update(self, ev):
        state = self.streams.get(ev["stream"])
        if state is None:
            self.updates["ignored"] += 1
            return
        state.update(priority_from_field(ev["priority"]))
        self.updates["applied"] += 1

    def send(self, tick):
        live = [sid for sid, st in self.streams.items() if st["left"] > 0]
        if not live:
            return None
        sid = min(live, key=lambda s: (self.streams[s]["urgency"], s))
        st = self.streams[sid]
        st["left"] -= 1
        if st["left"] == 0:
            st["finished_at"] = tick
        return sid

    def busy(self):
        return any(st["left"] > 0 for st in self.streams.values())


def evaluate_case(payload):
    name, events = _validate(payload)
    sched = Scheduler()
    timeline = []
    idx, tick = 0, 0
    while idx < len(events) or sched.busy():
        while idx < len(events) and events[idx]["at"] <= tick:
            ev = events[idx]
            if ev["op"] == "open":
                sched.open(ev, tick)
            else:
                sched.update(ev)
            idx += 1
        timeline.append(sched.send(tick))
        tick += 1
    streams = [{"stream": sid, "urgency": st["urgency"], "incremental": st["incremental"],
                "opened_at": st["opened_at"], "finished_at": st["finished_at"]}
               for sid, st in sorted(sched.streams.items())]
    return {"name": name, "valid": True, "error": None, "timeline": timeline,
            "streams": streams, "updates": dict(sched.updates)}

