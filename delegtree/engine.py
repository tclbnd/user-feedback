"""Replay task events over a delegation tree.

Implements the state machine described in README.md: cascading
cancellation (Kubernetes-style cascading deletion / asyncio Task
Groups), join barriers (ALL / ANY / QUORUM), wait-for-graph deadlock
detection, bounded retries and terminal-state guards.
"""

EVENT_TYPES = ("start", "succeed", "fail", "cancel", "wait")
TERMINAL = ("SUCCEEDED", "FAILED", "CANCELLED")
JOIN_MODES = ("ALL", "ANY", "QUORUM")
MAX_RETRIES_LIMIT = 5
DEFAULT_RETRIES = 1

# Step codes.
RETRIED = "RETRIED"
DUPLICATE = "DUPLICATE"
INVALID_TRANSITION = "INVALID_TRANSITION"
PARENT_NOT_RUNNING = "PARENT_NOT_RUNNING"
JOIN_MANAGED = "JOIN_MANAGED"
ALREADY_TERMINAL = "ALREADY_TERMINAL"
DEADLOCK_DETECTED = "DEADLOCK_DETECTED"

SOFT_OK_CODES = (RETRIED, DUPLICATE)

# Terminal state -> event type that counts as a same-kind duplicate.
_SAME_KIND = {"SUCCEEDED": "succeed", "FAILED": "fail", "CANCELLED": "cancel"}


class CaseError(ValueError):
    """Invalid input document."""


def _check_retries(value, where):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_RETRIES_LIMIT:
        raise CaseError(f"bad max_retries for {where}")
    return value


def validate(doc):
    if not isinstance(doc, dict):
        raise CaseError("expected an object")
    name = doc.get("name")
    if not isinstance(name, str) or not name:
        raise CaseError("expected a named case")
    default_retries = _check_retries(doc.get("max_retries", DEFAULT_RETRIES), "case")

    tasks = doc.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise CaseError("tasks must be a non-empty array")
    ids = []
    for t in tasks:
        if not isinstance(t, dict) or not isinstance(t.get("id"), str) or not t["id"]:
            raise CaseError("task id must be a non-empty string")
        ids.append(t["id"])
    if len(set(ids)) != len(ids):
        raise CaseError("duplicate task id")
    idset = set(ids)

    parent = {t["id"]: t.get("parent") for t in tasks}
    child_count = {i: 0 for i in ids}
    for t in tasks:
        p = t.get("parent")
        if p is not None:
            if p not in idset:
                raise CaseError(f"unknown parent for {t['id']}")
            child_count[p] += 1
        if "max_retries" in t:
            _check_retries(t["max_retries"], t["id"])
    for tid in ids:  # parent chains must be acyclic
        seen, node = set(), tid
        while node is not None:
            if node in seen:
                raise CaseError(f"parent cycle at {tid}")
            seen.add(node)
            node = parent[node]

    for t in tasks:
        j = t.get("join")
        if j is None:
            continue
        if not isinstance(j, dict) or j.get("mode") not in JOIN_MODES:
            raise CaseError(f"bad join mode for {t['id']}")
        kids = child_count[t["id"]]
        if kids == 0:
            raise CaseError(f"join task {t['id']} has no children")
        if j["mode"] == "QUORUM":
            k = j.get("k")
            if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= kids:
                raise CaseError(f"bad quorum k for {t['id']}")
        elif "k" in j:
            raise CaseError(f"unexpected k for {t['id']}")

    events = doc.get("events")
    if not isinstance(events, list) or not events:
        raise CaseError("events must be a non-empty array")
    for ev in events:
        if not isinstance(ev, dict) or ev.get("type") not in EVENT_TYPES or ev.get("task") not in idset:
            raise CaseError("bad event")
        if ev["type"] == "wait":
            if ev.get("on") not in idset:
                raise CaseError("bad wait target")
        elif "on" in ev:
            raise CaseError("only wait events take on")
    return name, tasks, events, default_retries


class Tree:
    def __init__(self, tasks, default_retries=DEFAULT_RETRIES):
        self.parent = {t["id"]: t.get("parent") for t in tasks}
        self.join = {t["id"]: t.get("join") for t in tasks}
        self.state = {t["id"]: "PENDING" for t in tasks}
        self.retries = {t["id"]: 0 for t in tasks}
        self.max_retries = {
            t["id"]: t["max_retries"] if "max_retries" in t else default_retries
            for t in tasks
        }
        self.children_map = {t["id"]: [] for t in tasks}
        for t in tasks:
            if t.get("parent") is not None:
                self.children_map[t["parent"]].append(t["id"])
        self.waits = set()  # explicit wait-for edges (task, on)
        self.deadlocks = 0
        self._target = {}
        for t in tasks:
            j = t.get("join")
            if not j:
                continue
            mode = j["mode"]
            self._target[t["id"]] = (
                len(self.children_map[t["id"]]) if mode == "ALL"
                else 1 if mode == "ANY"
                else j["k"]
            )
        # Deepest join tasks first so barriers settle bottom-up.
        self._join_order = sorted(self._target, key=self._depth, reverse=True)

    def _depth(self, tid):
        d, node = 0, self.parent[tid]
        while node is not None:
            d += 1
            node = self.parent[node]
        return d

    def _descendants(self, tid):
        out, stack = [], list(self.children_map[tid])
        while stack:
            node = stack.pop()
            out.append(node)
            stack.extend(self.children_map[node])
        return out

    def _cascade(self, tid):
        """Cascading deletion: every non-terminal descendant is CANCELLED."""
        for d in self._descendants(tid):
            if self.state[d] not in TERMINAL:
                self.state[d] = "CANCELLED"

    def _stabilize(self):
        """Re-evaluate join barriers until no RUNNING join task can settle."""
        changed = True
        while changed:
            changed = False
            for tid in self._join_order:
                if self.state[tid] != "RUNNING":
                    continue
                kids = self.children_map[tid]
                succ = sum(1 for k in kids if self.state[k] == "SUCCEEDED")
                live = sum(1 for k in kids if self.state[k] not in TERMINAL)
                target = self._target[tid]
                if succ >= target:
                    self.state[tid] = "SUCCEEDED"
                elif succ + live < target:
                    self.state[tid] = "FAILED"
                else:
                    continue
                self._cascade(tid)
                changed = True

    def _wait_graph(self):
        """Edges among non-terminal tasks: explicit waits plus RUNNING join
        tasks implicitly waiting on their non-terminal children."""
        adj = {}

        def add(a, b):
            if self.state[a] not in TERMINAL and self.state[b] not in TERMINAL:
                adj.setdefault(a, set()).add(b)

        for a, b in self.waits:
            add(a, b)
        for tid in self._join_order:
            if self.state[tid] == "RUNNING":
                for c in self.children_map[tid]:
                    add(tid, c)
        return adj

    def _creates_cycle(self, u, v):
        """True if adding edge u -> v closes a cycle in the wait-for graph."""
        if u == v:
            return True
        if self.state[v] in TERMINAL:
            return False  # terminal tasks are not in the graph
        adj = self._wait_graph()
        seen, stack = set(), [v]
        while stack:
            node = stack.pop()
            if node == u:
                return True
            if node in seen:
                continue
            seen.add(node)
            stack.extend(adj.get(node, ()))
        return False

    def handle(self, ev):
        tid, kind = ev["task"], ev["type"]
        state = self.state[tid]
        # Terminal-state guard takes priority over every other check.
        if state in TERMINAL:
            return DUPLICATE if _SAME_KIND[state] == kind else ALREADY_TERMINAL
        if kind == "start":
            if state != "PENDING":
                return INVALID_TRANSITION
            parent = self.parent[tid]
            if parent is not None and self.state[parent] != "RUNNING":
                return PARENT_NOT_RUNNING
            self.state[tid] = "RUNNING"
            return None
        if kind in ("succeed", "fail"):
            if self.join[tid] is not None:
                return JOIN_MANAGED
            if state != "RUNNING":
                return INVALID_TRANSITION
            if kind == "succeed":
                self.state[tid] = "SUCCEEDED"
            elif self.retries[tid] < self.max_retries[tid]:
                self.retries[tid] += 1
                return RETRIED
            else:
                self.state[tid] = "FAILED"
        elif kind == "cancel":
            self.state[tid] = "CANCELLED"
        else:  # wait
            if state != "RUNNING":
                return INVALID_TRANSITION
            if self._creates_cycle(tid, ev["on"]):
                self.deadlocks += 1
                return DEADLOCK_DETECTED
            self.waits.add((tid, ev["on"]))
            return None
        # A task just reached a terminal state: cascade, then settle joins.
        self._cascade(tid)
        self._stabilize()
        return None

    def apply(self, seq, ev):
        before = dict(self.state)
        code = self.handle(ev)
        changed = [{"task": t, "state": s} for t, s in sorted(self.state.items()) if before[t] != s]
        return {"seq": seq, "ok": code is None or code in SOFT_OK_CODES,
                "code": code, "changed": changed}


def evaluate_case(doc):
    name, tasks, events, default_retries = validate(doc)
    tree = Tree(tasks, default_retries)
    steps = [tree.apply(i, ev) for i, ev in enumerate(events, 1)]
    final = [{"id": t, "state": s, "retries": tree.retries[t]}
             for t, s in sorted(tree.state.items())]
    return {"name": name, "valid": True, "error": None, "steps": steps,
            "tasks": final, "deadlocks": tree.deadlocks}
