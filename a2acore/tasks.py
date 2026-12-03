"""Basic A2A task store prototype."""
import copy

VALID_STATES = ("submitted", "working", "input-required", "auth-required", "completed", "failed", "canceled", "rejected")
TERMINAL_STATES = frozenset(("completed", "failed", "canceled", "rejected"))
TRANSITIONS = {
    "submitted": frozenset(("working", "canceled", "failed", "rejected")),
    "working": frozenset(("input-required", "auth-required", "completed", "failed", "canceled")),
    "input-required": frozenset(("working", "canceled", "failed")),
    "auth-required": frozenset(("working", "canceled", "failed")),
}


class A2AError(ValueError):
    """Raised on malformed A2A case or schema inputs."""


class TaskStore:
    def __init__(self):
        self._tasks = {}
        self._contexts = {}

    def create_task(self, task_id, context_id, metadata=None):
        task = {
            "taskId": task_id, "contextId": context_id, "state": "submitted",
            "history": ["submitted"], "artifacts": {}, "metadata": copy.deepcopy(metadata or {}),
        }
        self._tasks[task_id] = task
        self._contexts.setdefault(context_id, []).append(task_id)
        return {"op": "create_task", "ok": True, "error_code": None, "error": None, "taskId": task_id, "contextId": context_id, "state": "submitted"}

    def transition(self, task_id, state, message=None):
        task = self._tasks.get(task_id)
        if task is None:
            return {"op": "transition", "ok": False, "error_code": "TASK_NOT_FOUND", "error": "task not found", "taskId": task_id, "from_state": None, "state": None, "terminal": None}
        prev = task["state"]
        task["state"] = state
        task["history"].append(state)
        return {"op": "transition", "ok": True, "error_code": None, "error": None, "taskId": task_id, "from_state": prev, "state": state, "terminal": state in TERMINAL_STATES}

    def artifact_chunk(self, task_id, artifact_id, parts, append=False, last_chunk=False, name=None):
        task = self._tasks.get(task_id)
        if task is None:
            return {"op": "artifact_chunk", "ok": False, "error_code": "TASK_NOT_FOUND", "error": "task not found", "taskId": task_id, "artifactId": artifact_id, "closed": None, "chunk_count": None, "parts": None}
        art = {"artifactId": artifact_id, "name": name, "closed": bool(last_chunk), "chunk_count": 1, "parts": copy.deepcopy(parts)}
        task["artifacts"][artifact_id] = art
        return {"op": "artifact_chunk", "ok": True, "error_code": None, "error": None, "taskId": task_id, "artifactId": artifact_id, "closed": art["closed"], "chunk_count": art["chunk_count"], "parts": copy.deepcopy(art["parts"])}

    def get_task(self, task_id):
        task = self._tasks.get(task_id)
        if task is None:
            return {"op": "get_task", "ok": False, "error_code": "TASK_NOT_FOUND", "error": "task not found", "task": None}
        arts = [copy.deepcopy(task["artifacts"][k]) for k in sorted(task["artifacts"])]
        snap = {"taskId": task["taskId"], "contextId": task["contextId"], "state": task["state"], "terminal": task["state"] in TERMINAL_STATES, "history": list(task["history"]), "artifacts": arts}
        return {"op": "get_task", "ok": True, "error_code": None, "error": None, "task": snap}

    def get_context(self, context_id):
        ids = self._contexts.get(context_id, [])
        rows = [{"taskId": tid, "state": self._tasks[tid]["state"], "terminal": self._tasks[tid]["state"] in TERMINAL_STATES, "artifact_count": len(self._tasks[tid]["artifacts"])} for tid in ids]
        active = sum(1 for r in rows if not r["terminal"])
        return {"op": "get_context", "ok": True, "error_code": None, "error": None, "contextId": context_id, "total_tasks": len(rows), "active_tasks": active, "tasks": rows}
