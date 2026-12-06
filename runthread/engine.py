"""Replay a thread's runs, tool rounds and terminal states."""
import json

ACTIVE = ("queued", "in_progress")
TERMINAL = ("completed", "failed", "cancelled", "expired")
# Statuses that still own the thread and therefore block new messages.
OPEN = ("queued", "in_progress", "requires_action", "cancelling")
TRANSITIONS = {
    "start": ("queued", "in_progress"), "assistant_message": ("in_progress", "in_progress"),
    "require_action": ("in_progress", "requires_action"), "submit_tool_outputs": ("requires_action", "in_progress"),
    "complete": ("in_progress", "completed"), "fail": ("in_progress", "failed"),
}


class RunThreadError(ValueError):
    """Invalid input document."""


def normalize_events(events):
    if not isinstance(events, list) or not events:
        raise RunThreadError("expected a non-empty events list")
    times = [event["now"] for event in events]
    if any(type(now) is not int or now < 0 for now in times) or times != sorted(times):
        raise RunThreadError("expected non-decreasing integer times")
    return events


class Engine:
    def __init__(self):
        self.runs, self.steps, self.threads = {}, {}, {}

    def handle(self, index, event):
        kind, run_id, now = event["type"], event.get("run_id"), event["now"]
        thread = event.get("thread_id")
        self.sweep_expired(now)
        if thread is not None:
            self.threads.setdefault(thread, [])
        run = self.runs.get(run_id)
        error = None
        if kind == "create_message":
            if any(r["thread_id"] == thread and r["status"] in OPEN for r in self.runs.values()):
                error = "THREAD_LOCKED"
            else:
                self.threads[thread].append(event["message_id"])
        elif kind == "create_run":
            if any(r["thread_id"] == thread and r["status"] in ACTIVE for r in self.runs.values()):
                error = "ACTIVE_RUN_EXISTS"
            else:
                run = {"run_id": run_id, "thread_id": thread, "status": "queued", "created_at": now,
                       "expires_at": now + event.get("expires_in", 600), "ended_at": None, "pending_tool_calls": []}
                self.runs[run_id], self.steps[run_id] = run, []
        elif run is None:
            error = "RUN_NOT_FOUND"
        else:
            error = self.advance(run, event)
        return {"index": index, "type": kind, "ok": error is None, "error_code": error,
                "run_id": run_id, "status": run["status"] if run else None}

    def sweep_expired(self, now):
        """Lazily park runs whose deadline has passed before replaying the next event."""
        for run in self.runs.values():
            if run["status"] != "cancelling" and run["status"] not in TERMINAL and now >= run["expires_at"]:
                self.finish(run, "expired", run["expires_at"])

    def finish(self, run, status, ended_at):
        run["status"], run["ended_at"], run["pending_tool_calls"] = status, ended_at, []
        for step in self.steps[run["run_id"]]:
            if step["status"] == "in_progress":
                step["status"] = "completed" if status == "completed" else "cancelled"

    def check_tool_outputs(self, run, event):
        pending = run["pending_tool_calls"]
        call_ids = [item["tool_call_id"] for item in event.get("tool_outputs", [])]
        if any(call_id not in pending for call_id in call_ids):
            return "UNKNOWN_TOOL_CALL"
        if len(set(call_ids)) != len(call_ids):
            return "DUPLICATE_TOOL_OUTPUT"
        if set(call_ids) != set(pending):
            return "MISSING_TOOL_OUTPUT"
        return None

    def advance(self, run, event):
        kind, run_id, now = event["type"], run["run_id"], event["now"]
        if run["status"] == "expired":
            return "RUN_EXPIRED"
        if kind == "cancel":
            if run["status"] in ("queued", "in_progress", "requires_action"):
                run["status"] = "cancelling"
                return None
            if run["status"] == "cancelling":
                self.finish(run, "cancelled", now)
                return None
            return "INVALID_TRANSITION"
        before, after = TRANSITIONS.get(kind, (None, None))
        if run["status"] != before:
            return "INVALID_TRANSITION"
        steps = self.steps[run_id]
        if kind in ("assistant_message", "require_action"):
            message, calls = event.get("message_id"), event.get("tool_call_ids", [])
            if message is not None:
                self.threads[run["thread_id"]].append(message)
            steps.append({"step_id": f"{run_id}/step_{len(steps) + 1}", "run_id": run_id,
                          "type": "message_creation" if message is not None else "tool_calls",
                          "status": "in_progress", "message_id": message, "tool_call_ids": calls})
            run["pending_tool_calls"] = calls
        elif kind == "submit_tool_outputs":
            error = self.check_tool_outputs(run, event)
            if error is not None:
                return error
            for step in steps:
                step["status"] = "completed"
            run["pending_tool_calls"] = []
        elif kind == "complete":
            for step in steps:
                step["status"] = "completed"
        if after in TERMINAL:
            if kind == "fail":
                self.finish(run, after, now)
                return None
            run["ended_at"] = now
        run["status"] = after

    def snapshot(self):
        runs = sorted(self.runs.values(), key=lambda row: (row["created_at"], row["run_id"]))
        steps = [step for run in runs for step in self.steps[run["run_id"]]]
        return runs, steps, [{"thread_id": t, "messages": self.threads[t]} for t in sorted(self.threads)]


def evaluate_case(doc):
    if not isinstance(doc, dict) or not doc.get("name"):
        raise RunThreadError("expected a named case")
    engine = Engine()
    results = [engine.handle(i, event) for i, event in enumerate(normalize_events(doc.get("events")))]
    runs, steps, threads = engine.snapshot()
    return {"name": doc["name"], "valid": True, "error": None,
            "results": results, "runs": runs, "steps": steps, "threads": threads}


def read_report(path):
    doc = None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return {"file": path.name, **evaluate_case(doc)}
    except (ValueError, KeyError, TypeError, OSError) as exc:
        name = doc.get("name") if isinstance(doc, dict) else None
        return {"file": path.name, "name": name if isinstance(name, str) else path.stem, "valid": False,
                "error": str(exc) or type(exc).__name__, "results": None, "runs": None, "steps": None, "threads": None}
