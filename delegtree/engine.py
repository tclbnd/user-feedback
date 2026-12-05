"""Replay task events over a delegation tree."""

EVENT_TYPES = ("start", "succeed", "fail", "cancel", "wait")
TERMINAL = ("SUCCEEDED", "FAILED", "CANCELLED")


class CaseError(ValueError):
    """Invalid input document."""


def validate(doc):
    if not isinstance(doc, dict) or not doc.get("name"):
        raise CaseError("expected a named case")
    tasks = doc.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise CaseError("tasks must be a non-empty array")
    ids = [t["id"] for t in tasks]
    if len(set(ids)) != len(ids):
        raise CaseError("duplicate task id")
    for t in tasks:
        if t.get("parent") is not None and t["parent"] not in ids:
            raise CaseError(f"unknown parent for {t['id']}")
        if t.get("join") and t["join"].get("mode") not in ("ALL", "ANY", "QUORUM"):
            raise CaseError(f"bad join mode for {t['id']}")
    events = doc.get("events")
    if not isinstance(events, list) or not events:
        raise CaseError("events must be a non-empty array")
    for ev in events:
        if ev.get("type") not in EVENT_TYPES or ev.get("task") not in ids:
            raise CaseError("bad event")
    return doc["name"], tasks, events


class Tree:
    def __init__(self, tasks):
        self.parent = {t["id"]: t.get("parent") for t in tasks}
        self.join = {t["id"]: t.get("join") for t in tasks}
        self.state = {t["id"]: "PENDING" for t in tasks}

    def children(self, tid):
        return [t for t, p in self.parent.items() if p == tid]

    def settle(self, tid):
        """Close a join task once every child has finished."""
        if tid is None or not self.join[tid] or self.state[tid] != "RUNNING":
            return
        kids = self.children(tid)
        if all(self.state[k] in TERMINAL for k in kids):
            ok = all(self.state[k] == "SUCCEEDED" for k in kids)
            self.state[tid] = "SUCCEEDED" if ok else "FAILED"
            self.settle(self.parent[tid])

    def handle(self, ev):
        tid, kind = ev["task"], ev["type"]
        state = self.state[tid]
        if kind == "start":
            if state != "PENDING":
                return "INVALID_TRANSITION"
            parent = self.parent[tid]
            if parent is not None and self.state[parent] != "RUNNING":
                return "PARENT_NOT_RUNNING"
            self.state[tid] = "RUNNING"
        elif kind in ("succeed", "fail"):
            if state != "RUNNING":
                return "INVALID_TRANSITION"
            self.state[tid] = "SUCCEEDED" if kind == "succeed" else "FAILED"
            self.settle(self.parent[tid])
        elif kind == "cancel":
            self.state[tid] = "CANCELLED"
            self.settle(self.parent[tid])
        else:
            return "INVALID_TRANSITION"
        return None

    def apply(self, seq, ev):
        before = dict(self.state)
        code = self.handle(ev)
        changed = [{"task": t, "state": s} for t, s in sorted(self.state.items()) if before[t] != s]
        return {"seq": seq, "ok": code is None, "code": code, "changed": changed}


def evaluate_case(doc):
    name, tasks, events = validate(doc)
    tree = Tree(tasks)
    steps = [tree.apply(i, ev) for i, ev in enumerate(events, 1)]
    final = [{"id": t, "state": s, "retries": 0} for t, s in sorted(tree.state.items())]
    return {"name": name, "valid": True, "error": None, "steps": steps, "tasks": final, "deadlocks": 0}
