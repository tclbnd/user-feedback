"""Offline replay engine for the multi-granularity lock manager.

Follows Gray et al. 1976, "Granularity of Locks and Degrees of Consistency
in a Shared Data Base", section 3 (IS/IX/S/SIX/X compatibility matrix,
least-upper-bound merging of repeated requests by one transaction, the
intention-lock protocol over the db/table/row hierarchy, and conversion
queue ordering), plus Gray & Reuter, "Transaction Processing",
sections 7.11-7.12 (wait-for graph, cycle membership and victim
selection).  The repository README states the concrete replay conventions.
"""
import re

MODES = ("IS", "IX", "S", "SIX", "X")
MODE_SET = frozenset(MODES)
ROW_MODES = frozenset(("S", "X"))
MAX_EVENTS = 10000

# README grammar: each segment is [A-Za-z0-9_]+ and there are 1..3 levels.
_RES_RE = re.compile(r"[A-Za-z0-9_]+(?:/[A-Za-z0-9_]+){0,2}")
# Backward-compatible name for the resource grammar (now ASCII-anchored).
RES_PATTERN = _RES_RE

# Compatibility matrix keyed by the *requested* mode; the set lists holder
# modes compatible with that request (Gray 1976, section 3 matrix).
COMPAT = {
    "IS": frozenset(("IS", "IX", "S")),
    "IX": frozenset(("IS", "IX")),
    "S": frozenset(("IS", "S")),
    "SIX": frozenset(),
    "X": frozenset(),
}

# Least-upper-bound (union) table for two modes held/requested by the same
# transaction on one granule; S joined with IX is SIX (the classic upgrade).
_LUB_TABLE = {
    "IS":  ("IS", "IX",  "S",   "SIX", "X"),
    "IX":  ("IX", "IX",  "SIX", "SIX", "X"),
    "S":   ("S",  "SIX", "S",   "SIX", "X"),
    "SIX": ("SIX", "SIX", "SIX", "SIX", "X"),
    "X":   ("X",  "X",   "X",   "X",   "X"),
}
LUB = {
    held: {requested: _LUB_TABLE[held][MODES.index(requested)] for requested in MODES}
    for held in MODES
}

# Modes a transaction must hold on each ancestor granule when requesting a
# mode on a descendant.  S needs read-intent on the path (any lock suffices
# because every mode is at least an intention-grade lock); SIX and X need
# exclusive intention (IX, SIX or X).
_ANCESTOR_MODES = {
    "IS": MODE_SET,
    "IX": MODE_SET,
    "S": MODE_SET,
    "SIX": frozenset(("IX", "SIX", "X")),
    "X": frozenset(("IX", "SIX", "X")),
}

VALID_OPS = ("lock", "commit", "rollback")


class LockError(ValueError):
    """Raised when a replay case is structurally invalid."""


def _positive_int(value):
    # bool is a subclass of int in Python but JSON true/false is not a tx id.
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def validate_case(case):
    """Validate the case envelope and every event; raise LockError if invalid."""
    if not isinstance(case, dict):
        raise LockError("case must be a JSON object")
    name = case.get("name")
    if not isinstance(name, str) or not name:
        raise LockError("name must be a non-empty string")
    events = case.get("events")
    if not isinstance(events, list) or not events:
        raise LockError("events must be a non-empty list")
    if len(events) > MAX_EVENTS:
        raise LockError("events must contain at most %d items" % MAX_EVENTS)
    for index, event in enumerate(events):
        if not isinstance(event, dict):
            raise LockError("event %d must be an object" % index)
        op = event.get("op")
        if op not in VALID_OPS:
            raise LockError("event %d: op must be lock, commit or rollback" % index)
        tx = event.get("tx")
        if not _positive_int(tx):
            raise LockError("event %d: tx must be a positive integer" % index)
        keys = set(event)
        if op == "lock":
            if keys != {"op", "tx", "res", "mode"}:
                raise LockError(
                    "event %d: lock events must contain exactly op, tx, res, mode" % index
                )
            res = event["res"]
            mode = event["mode"]
            if not isinstance(res, str) or _RES_RE.fullmatch(res) is None:
                raise LockError("event %d: res must be db, db/table or db/table/row" % index)
            if mode not in MODE_SET:
                raise LockError("event %d: mode must be IS, IX, S, SIX or X" % index)
            if res.count("/") == 2 and mode not in ROW_MODES:
                raise LockError("event %d: row-level locks only accept S or X" % index)
        elif keys != {"op", "tx"}:
            raise LockError(
                "event %d: %s events must only contain op and tx" % (index, op)
            )


class LockTable:
    """Lock table with per-resource queues and wait-for graph state."""

    def __init__(self):
        self.holders = {}       # res -> {tx: mode}
        self.queues = {}        # res -> [{"tx", "mode", "upgrade"}]
        self.state = {}         # tx -> active | waiting | committed | aborted
        self.blocked_on = {}    # tx -> res holding its pending queue entry
        self.rows = {}          # tx -> {row res} where row-level X was acquired
        self.deadlocks = []     # [{"event", "cycle", "victim"}]

    # ------------------------------------------------------------- grant logic
    def can_grant(self, res, mode, tx=None):
        """Whether ``mode`` is grantable against current holders.

        The requesting tx itself is excluded when ``tx`` is given: a
        conversion still records its old mode in ``holders`` until the
        upgraded mode is granted in place.  Calling with ``tx=None`` keeps
        the historical whole-table check.
        """
        for holder, held_mode in self.holders.get(res, {}).items():
            if tx is not None and holder == tx:
                continue
            if held_mode not in COMPAT[mode]:
                return False
        return True

    # Descriptive alias used inside the replay/wake paths.
    compatible = can_grant

    def give(self, tx, res, mode):
        self.holders.setdefault(res, {})[tx] = mode
        if res.count("/") == 2 and mode == "X":
            self.rows.setdefault(tx, set()).add(res)

    def intention_missing(self, tx, res, mode):
        """Gray section 3 hierarchy protocol: hold a sufficient lock on each ancestor."""
        segments = res.split("/")
        for depth in range(1, len(segments)):
            ancestor = "/".join(segments[:depth])
            held_mode = self.holders.get(ancestor, {}).get(tx)
            if held_mode is None or held_mode not in _ANCESTOR_MODES[mode]:
                return True
        return False

    def enqueue(self, res, waiter):
        """Insert a waiter per the README queue discipline.

        Conversion requests follow earlier conversions and precede all new
        requests; the remainder keeps arrival order.
        """
        queue = self.queues.setdefault(res, [])
        if not waiter["upgrade"]:
            queue.append(waiter)
            return
        pos = 0
        while pos < len(queue) and queue[pos]["upgrade"]:
            pos += 1
        queue.insert(pos, waiter)

    # ----------------------------------------------------------- wait-for graph
    def blockers(self, tx):
        res = self.blocked_on.get(tx)
        if res is None:
            return set()
        entry = next((w for w in self.queues.get(res, []) if w["tx"] == tx), None)
        if entry is None:
            return set()
        return {
            holder
            for holder, held_mode in self.holders.get(res, {}).items()
            if holder != tx and held_mode not in COMPAT[entry["mode"]]
        }

    def wait_graph(self):
        """Edge waiter -> holder for every transaction currently waiting."""
        graph = {}
        for tx, res in self.blocked_on.items():
            entry = next((w for w in self.queues.get(res, []) if w["tx"] == tx), None)
            if entry is None:
                continue
            graph[tx] = {
                holder
                for holder, held_mode in self.holders.get(res, {}).items()
                if holder != tx and held_mode not in COMPAT[entry["mode"]]
            }
        return graph

    @staticmethod
    def _reachable(start, graph):
        seen = {start}
        stack = [start]
        while stack:
            node = stack.pop()
            for nxt in graph.get(node, ()):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return seen

    def cycle_members(self, tx, graph):
        """All tx mutually reachable with ``tx`` (the deadlock SCC ring)."""
        forward = self._reachable(tx, graph)
        reverse_graph = {}
        for waiter, blockers in graph.items():
            for blocker in blockers:
                reverse_graph.setdefault(blocker, set()).add(waiter)
        backward = self._reachable(tx, reverse_graph)
        return sorted(forward & backward)

    def modified_count(self, tx):
        return len(self.rows.get(tx, ()))

    def detect_deadlock(self, tx, step, out):
        graph = self.wait_graph()
        cycle = self.cycle_members(tx, graph)
        if len(cycle) < 2:
            return None
        # Victim: fewest acquired row-level X locks; ties -> largest tx id.
        victim = min(
            cycle,
            key=lambda candidate: (self.modified_count(candidate), -candidate),
        )
        self.deadlocks.append({"event": step, "cycle": cycle, "victim": victim})
        out["aborted"].append(victim)
        self.finish(victim, "aborted", out)
        return victim

    # -------------------------------------------------------------- lifecycle
    def finish(self, tx, state, out):
        """Release all locks of tx, drop its pending request, wake waiters."""
        for holders in self.holders.values():
            holders.pop(tx, None)
        res = self.blocked_on.pop(tx, None)
        if res is not None:
            queue = self.queues.get(res)
            if queue is not None:
                queue[:] = [w for w in queue if w["tx"] != tx]
        self.state[tx] = state
        self.wake_waiters(out)

    def wake_waiters(self, out):
        """Grant queue heads that became grantable; output stays res-sorted."""
        for res in sorted(self.queues):
            queue = self.queues[res]
            while queue and self.compatible(res, queue[0]["mode"], queue[0]["tx"]):
                waiter = queue.pop(0)
                self.give(waiter["tx"], res, waiter["mode"])
                self.state[waiter["tx"]] = "active"
                self.blocked_on.pop(waiter["tx"], None)
                out["granted"].append(
                    {"tx": waiter["tx"], "res": res, "mode": waiter["mode"]}
                )

    # ----------------------------------------------------------------- replay
    def lock(self, tx, res, mode, step, out):
        if self.intention_missing(tx, res, mode):
            return "INTENTION_MISSING"

        current = self.holders.get(res, {}).get(tx)
        target = LUB[current][mode] if current is not None else mode

        if current == target:
            # A re-request that does not strengthen the held mode is a
            # no-op grant; it must never downgrade the existing lock.
            return "GRANTED"

        if self.compatible(res, target, tx):
            self.give(tx, res, target)
            return "GRANTED"

        waiter = {"tx": tx, "mode": target, "upgrade": current is not None}
        self.enqueue(res, waiter)
        self.state[tx] = "waiting"
        self.blocked_on[tx] = res

        victim = self.detect_deadlock(tx, step, out)
        if victim == tx:
            return "DEADLOCK_VICTIM"
        return "WAITING"

    def apply(self, step, event):
        tx = event["tx"]
        self.state.setdefault(tx, "active")
        out = {
            "op": event["op"],
            "tx": tx,
            "code": None,
            "aborted": [],
            "granted": [],
        }
        if self.state[tx] in ("committed", "aborted"):
            out["code"] = "TX_ENDED"
        elif self.state[tx] == "waiting":
            # The tx is suspended on an earlier request; later events for it
            # are not applied until it is resumed or terminated by resolution.
            out["code"] = "TX_WAITING"
        elif event["op"] == "lock":
            out["code"] = self.lock(tx, event["res"], event["mode"], step, out)
        elif event["op"] == "commit":
            self.finish(tx, "committed", out)
            out["code"] = "COMMITTED"
        else:
            self.finish(tx, "aborted", out)
            out["code"] = "ROLLED_BACK"
        return out

    def report(self):
        locks = []
        for res in sorted(set(self.holders) | set(self.queues)):
            held = self.holders.get(res, {})
            queue = self.queues.get(res, [])
            if not held and not queue:
                continue
            locks.append({
                "res": res,
                "holders": [
                    {"tx": tx, "mode": mode} for tx, mode in sorted(held.items())
                ],
                "waiting": [
                    {"tx": w["tx"], "mode": w["mode"], "upgrade": w["upgrade"]}
                    for w in queue
                ],
            })
        txs = [
            {"tx": tx, "state": state, "modified": self.modified_count(tx)}
            for tx, state in sorted(self.state.items())
        ]
        return locks, txs


def evaluate_case(case):
    validate_case(case)
    table = LockTable()
    results = [table.apply(index, event) for index, event in enumerate(case["events"])]
    locks, txs = table.report()
    return {
        "name": case["name"],
        "valid": True,
        "error": None,
        "results": results,
        "locks": locks,
        "txs": txs,
        "deadlocks": table.deadlocks,
    }
