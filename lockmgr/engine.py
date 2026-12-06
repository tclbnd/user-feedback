"""Replay lock and commit events against a database/table/row lock table."""
import re

MODES = ("IS", "IX", "S", "SIX", "X")
RES_PATTERN = re.compile(r"^\w+(/\w+){0,2}$")

COMPAT = {
    "IS": {"IS", "IX", "S"},
    "IX": {"IS"},
    "S": {"IS", "S"},
    "SIX": set(),
    "X": set(),
}


class LockError(ValueError):
    pass


class LockTable:
    def __init__(self):
        self.holders = {}
        self.queues = {}
        self.state = {}
        self.blocked_on = {}
        self.rows = {}
        self.deadlocks = []

    def can_grant(self, res, mode):
        return all(m in COMPAT[mode] for m in self.holders.get(res, {}).values())

    def give(self, tx, res, mode):
        self.holders.setdefault(res, {})[tx] = mode
        if res.count("/") == 2 and mode == "X":
            self.rows.setdefault(tx, set()).add(res)

    def blockers(self, tx):
        res = self.blocked_on.get(tx)
        if res is None:
            return set()
        mode = next(w["mode"] for w in self.queues[res] if w["tx"] == tx)
        return {h for h, m in self.holders.get(res, {}).items() if h != tx and m not in COMPAT[mode]}

    def lock(self, tx, res, mode, step, out):
        if self.holders.get(res, {}).get(tx) == mode:
            return "GRANTED"
        if self.can_grant(res, mode):
            self.give(tx, res, mode)
            return "GRANTED"
        upgrade = tx in self.holders.get(res, {})
        self.queues.setdefault(res, []).append({"tx": tx, "mode": mode, "upgrade": upgrade})
        self.state[tx] = "waiting"
        self.blocked_on[tx] = res
        for other in self.blockers(tx):
            if tx in self.blockers(other):
                self.deadlocks.append({"event": step, "cycle": sorted([tx, other]), "victim": tx})
                out["aborted"].append(tx)
                self.finish(tx, "aborted", out)
                return "DEADLOCK_VICTIM"
        return "WAITING"

    def finish(self, tx, state, out):
        for held in self.holders.values():
            held.pop(tx, None)
        res = self.blocked_on.pop(tx, None)
        if res:
            self.queues[res] = [w for w in self.queues[res] if w["tx"] != tx]
        self.state[tx] = state
        for res in sorted(self.queues):
            queue = self.queues[res]
            while queue and self.can_grant(res, queue[0]["mode"]):
                w = queue.pop(0)
                self.give(w["tx"], res, w["mode"])
                self.state[w["tx"]] = "active"
                self.blocked_on.pop(w["tx"], None)
                out["granted"].append({"tx": w["tx"], "res": res, "mode": w["mode"]})

    def apply(self, step, ev):
        tx = ev["tx"]
        self.state.setdefault(tx, "active")
        out = {"op": ev["op"], "tx": tx, "code": None, "aborted": [], "granted": []}
        if self.state[tx] in ("committed", "aborted"):
            out["code"] = "TX_ENDED"
        elif ev["op"] == "lock":
            out["code"] = self.lock(tx, ev["res"], ev["mode"], step, out)
        elif ev["op"] == "commit":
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
            if held or queue:
                locks.append({"res": res, "holders": [{"tx": t, "mode": m} for t, m in sorted(held.items())],
                              "waiting": [dict(w) for w in queue]})
        txs = [{"tx": t, "state": s, "modified": len(self.rows.get(t, ()))} for t, s in sorted(self.state.items())]
        return locks, txs


def evaluate_case(case):
    if not isinstance(case, dict) or not case.get("name"):
        raise LockError("missing case name")
    events = case.get("events")
    if not isinstance(events, list) or not events:
        raise LockError("events must be a non-empty list")
    for i, ev in enumerate(events):
        if ev.get("op") not in ("lock", "commit", "rollback") or not isinstance(ev.get("tx"), int):
            raise LockError(f"event {i}: bad op or tx")
        if ev["op"] == "lock" and (ev.get("mode") not in MODES or not RES_PATTERN.match(str(ev.get("res")))):
            raise LockError(f"event {i}: bad res or mode")
    table = LockTable()
    results = [table.apply(i, ev) for i, ev in enumerate(events)]
    locks, txs = table.report()
    return {"name": case["name"], "valid": True, "error": None, "results": results,
            "locks": locks, "txs": txs, "deadlocks": table.deadlocks}
