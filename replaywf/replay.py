"""Deterministic replay of workflow event histories and nondeterminism diagnosis."""
import hashlib
import json

DEFAULT_VERSION = -1
# command name -> (event type, id field, argument builder for command, argument builder for event)
COMMANDS = {
    "ScheduleActivity": ("ActivityScheduled", "activity_id",
                         lambda c: {"type": c.get("activity_type"), "input": c.get("input")},
                         lambda e: {"type": e.get("activity_type"), "input": e.get("input")}),
    "StartTimer": ("TimerStarted", "timer_id", lambda c: c.get("duration"), lambda e: e.get("duration")),
    "RecordSideEffect": ("SideEffectRecorded", "side_effect_id", lambda c: None, lambda e: None),
    "UpsertSearchAttr": ("SearchAttrUpserted", None, lambda c: c.get("attrs"), lambda e: e.get("attrs")),
    "CompleteWorkflow": ("WorkflowCompleted", None, lambda c: c.get("result"), lambda e: e.get("result")),
    "ContinueAsNew": ("ContinuedAsNew", None, lambda c: c.get("input"), lambda e: e.get("input")),
}
COMMAND_EVENTS = {spec[0] for spec in COMMANDS.values()} | {"MarkerRecorded"}
INPUT_EVENTS = {"SignalReceived", "CancelRequested"}
OTHER_EVENTS = {"WorkflowStarted", "WorkflowTaskCompleted", "ActivityCompleted", "TimerFired"}
TERMINAL = {"WorkflowCompleted", "ContinuedAsNew"}
BOUNDARY = "WorkflowTaskCompleted"


class ReplayError(Exception):
    """Schema level problem with an input file."""


class Failure(Exception):
    def __init__(self, code, kind, event_id=None, step=None):
        super().__init__(code)
        self.code = code
        self.detail = {"kind": kind, "event_id": event_id, "step": step}


class Halt(Exception):
    pass


def args_hash(value):
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def check_history(events):
    closed = False
    for index, ev in enumerate(events):
        if ev["id"] != index + 1:
            raise Failure("CORRUPTED_HISTORY", "EVENT_ID", ev["id"])
        if closed:
            raise Failure("CORRUPTED_HISTORY", "AFTER_CLOSE", ev["id"])
        if (index == 0) != (ev["type"] == "WorkflowStarted"):
            raise Failure("CORRUPTED_HISTORY", "FIRST_EVENT", ev["id"])
        if ev["type"] in TERMINAL:
            closed = True


class Replayer:
    def __init__(self, events):
        self.events = events
        self.cursor = 0
        self.matched = 0
        self.versions = {}
        self.side_effects = {}
        self.new_commands = []
        self.delivered = set()
        self.status = "running"

    def _next_command(self, start=None):
        for j in range(self.cursor if start is None else start, len(self.events)):
            if self.events[j]["type"] in COMMAND_EVENTS:
                return j
        return None

    def _boundary_after(self, index):
        for j in range(index + 1, len(self.events)):
            if self.events[j]["type"] == BOUNDARY:
                return j
        return None

    def run(self, steps, path=""):
        for i, step in enumerate(steps):
            where = f"{path}{i}"
            cmd = step["cmd"]
            if cmd in COMMANDS:
                self._command(step, where)
            elif cmd == "GetVersion":
                version = self._get_version(step, where)
                self.run(step.get("branches", {}).get(str(version), []), f"{where}.{version}.")
            elif cmd == "AwaitSignal":
                self._await(step, where)
            else:
                raise ReplayError(f"unknown cmd: {cmd!r}")

    def _command(self, step, where):
        etype, id_field, cargs, eargs = COMMANDS[step["cmd"]]
        cid = step.get(id_field) if id_field else None
        j = self._next_command()
        if j is None:
            self.new_commands.append({"cmd": step["cmd"], "id": cid, "args_hash": args_hash(cargs(step))})
        else:
            ev = self.events[j]
            if ev["type"] != etype:
                raise Failure("NONDETERMINISM_ERROR", "TYPE", ev["id"], where)
            if id_field and ev.get(id_field) != cid:
                raise Failure("NONDETERMINISM_ERROR", "ID", ev["id"], where)
            if args_hash(cargs(step)) != args_hash(eargs(ev)):
                raise Failure("NONDETERMINISM_ERROR", "ARGS", ev["id"], where)
            if etype == "SideEffectRecorded":
                self.side_effects[cid] = ev.get("value")
            self.cursor = j + 1
            self.matched += 1
        if step["cmd"] == "CompleteWorkflow":
            self.status = "completed"
            raise Halt()
        if step["cmd"] == "ContinueAsNew":
            self.status = "continued_as_new"
            raise Halt()

    def _get_version(self, step, where):
        change, low, high = step["change_id"], step["min"], step["max"]
        if change in self.versions:
            version = self.versions[change]
        else:
            j = self._next_command()
            if j is not None and self.events[j]["type"] == "MarkerRecorded" and self.events[j].get("change_id") == change:
                version = self.events[j]["version"]
                self.cursor = j + 1
                self.matched += 1
            elif j is None:
                # New execution: record the marker with max supported version.
                version = high
                self.new_commands.append({"cmd": "RecordMarker", "id": change, "args_hash": args_hash(high)})
            else:
                # Replaying an old history that predates this change: default version.
                version = DEFAULT_VERSION
            self.versions[change] = version
        if not low <= version <= high:
            raise Failure("UNSUPPORTED_VERSION", "VERSION", None, where)
        return version

    def _await(self, step, where):
        wants_cancel = "on_cancel" in step
        best = None
        for k, ev in enumerate(self.events):
            if k in self.delivered or ev["type"] not in INPUT_EVENTS:
                continue
            is_cancel = ev["type"] == "CancelRequested"
            if is_cancel and not wants_cancel:
                continue
            if not is_cancel and ev.get("name") != step["name"]:
                continue
            # Inputs are delivered at the first workflow task boundary after them.
            b = self._boundary_after(k)
            if b is None:
                continue
            # Prefer the earliest boundary; on the same boundary cancellation wins.
            rank = (b, 0 if is_cancel else 1, k)
            if best is None or rank < best[0]:
                best = (rank, k, b, is_cancel)
        if best is None:
            self.status = "blocked"
            raise Halt()
        _rank, k, b, is_cancel = best
        self.delivered.add(k)
        if b + 1 > self.cursor:
            j = self._next_command()
            if j is not None and j < b:
                raise Failure("NONDETERMINISM_ERROR", "UNMATCHED_EVENT", self.events[j]["id"], where)
            self.cursor = b + 1
        if is_cancel:
            self.run(step["on_cancel"], f"{where}.cancel.")
            raise Halt()


def replay(events, workflow):
    check_history(events)
    r = Replayer(events)
    try:
        r.run(workflow)
    except Halt:
        pass
    j = r._next_command()
    if j is not None:
        raise Failure("NONDETERMINISM_ERROR", "UNMATCHED_EVENT", events[j]["id"], None)
    return {"status": r.status, "matched": r.matched, "versions": r.versions, "side_effects": r.side_effects,
            "new_commands": r.new_commands}


REQUIRED = {
    "ActivityScheduled": ("activity_id", "activity_type"), "TimerStarted": ("timer_id",), "SideEffectRecorded": ("side_effect_id",),
    "MarkerRecorded": ("change_id", "version"), "SignalReceived": ("name",),
}


def _events(raw):
    if not isinstance(raw, list) or not raw:
        raise ReplayError("history must be a non-empty list")
    for ev in raw:
        if not isinstance(ev, dict) or not isinstance(ev.get("id"), int) or isinstance(ev.get("id"), bool):
            raise ReplayError("event needs an integer id")
        if ev.get("type") not in COMMAND_EVENTS | INPUT_EVENTS | OTHER_EVENTS:
            raise ReplayError(f"unknown event type: {ev.get('type')!r}")
        if any(f not in ev for f in REQUIRED.get(ev["type"], ())):
            raise ReplayError(f"event {ev['id']} misses fields")
    return raw


def _steps(raw):
    if not isinstance(raw, list):
        raise ReplayError("workflow steps must be a list")
    for st in raw:
        if not isinstance(st, dict) or not isinstance(st.get("cmd"), str):
            raise ReplayError("step needs a cmd")
        if st["cmd"] == "GetVersion":
            if not isinstance(st.get("change_id"), str) or not all(isinstance(st.get(k), int) for k in ("min", "max")):
                raise ReplayError("GetVersion needs change_id, min and max")
            if not isinstance(st.get("branches", {}), dict):
                raise ReplayError("branches must be an object")
            for sub in st.get("branches", {}).values():
                _steps(sub)
        elif st["cmd"] == "AwaitSignal":
            if not isinstance(st.get("name"), str):
                raise ReplayError("AwaitSignal needs a name")
            if "on_cancel" in st:
                _steps(st["on_cancel"])
        elif st["cmd"] not in COMMANDS:
            raise ReplayError(f"unknown cmd: {st['cmd']!r}")
    return raw


def evaluate_case(payload):
    if not isinstance(payload, dict):
        raise ReplayError("top level must be an object")
    name = payload.get("name")
    ops = payload.get("operations")
    if not isinstance(name, str) or not name:
        raise ReplayError("name must be a non-empty string")
    if not isinstance(ops, list) or not ops:
        raise ReplayError("operations must be a non-empty list")
    results = []
    for op in ops:
        if not isinstance(op, dict) or op.get("op") != "replay":
            raise ReplayError("each operation must be {\"op\": \"replay\", ...}")
        events, workflow = _events(op.get("history")), _steps(op.get("workflow"))
        try:
            body = replay(events, workflow)
            results.append({"op": "replay", "ok": True, "error_code": None, **body})
        except Failure as exc:
            results.append({"op": "replay", "ok": False, "error_code": exc.code, "detail": exc.detail})
    return {"name": name, "valid": True, "error": None, "results": results}
