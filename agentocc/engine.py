"""In-memory blackboard with a single lease and document snapshots."""
import copy

DEFAULT_TTL = 30
OPS = ("ACQUIRE", "RENEW", "RELEASE", "WRITE")


class BoardError(ValueError):
    """Invalid operation document."""


def three_way_merge(base, ours, theirs):
    """Collect changes to top-level members."""
    merged, conflicts = {}, []
    for key in dict.fromkeys([*ours, *theirs]):
        before, current, incoming = base.get(key), ours.get(key), theirs.get(key)
        value = current
        if current == before:
            value = incoming
        elif incoming not in (current, before):
            conflicts.append("/" + key)
        if value is not None:
            merged[key] = value
    return merged, conflicts


class Board:
    def __init__(self, doc):
        self.history = {0: copy.deepcopy(doc)}
        self.lease = None
        self.fencing_token = 0

    @property
    def version(self):
        return len(self.history) - 1

    @property
    def doc(self):
        return self.history[self.version]

    def apply(self, op):
        kind, agent, now = op["op"], op["agent"], op["now"]
        if self.lease and now > self.lease["expires"]:
            self.lease = None
        if kind == "ACQUIRE":
            if self.lease and self.lease["agent"] != agent:
                return {"code": "LEASE_HELD"}
            self.fencing_token += 1
            expires = now + op.get("ttl", DEFAULT_TTL)
            self.lease = {"agent": agent, "token": self.fencing_token, "expires": expires}
            return {"code": "OK", "token": self.fencing_token, "expires": expires}
        if self.lease is None:
            return {"code": "NO_LEASE"}
        if self.lease["agent"] != agent:
            return {"code": "NOT_HOLDER"}
        if kind == "RENEW":
            expires = now + op.get("ttl", DEFAULT_TTL)
            self.lease["expires"] = expires
            return {"code": "OK", "token": self.lease["token"], "expires": expires}
        if kind == "RELEASE":
            self.lease = None
            return {"code": "OK"}
        return self.write(op)

    def write(self, op):
        base = op["base_version"]
        incoming = op["doc"]
        code = "OK"
        if base != self.version:
            if not op.get("merge", True):
                return {"code": "VERSION_CONFLICT"}
            incoming, conflicts = three_way_merge(self.history[base], self.doc, incoming)
            if conflicts:
                return {"code": "CONFLICT", "conflicts": conflicts}
            code = "MERGED"
        self.history[self.version + 1] = copy.deepcopy(incoming)
        return {"code": code, "version": self.version}


def evaluate_case(case):
    if not isinstance(case, dict) or not case.get("name") or not case.get("operations"):
        raise BoardError("expected a named case with operations")
    board = Board(case.get("doc", {}))
    results = []
    for op in case["operations"]:
        kind = op.get("op")
        if kind not in OPS:
            raise BoardError(f"unknown op {kind!r}")
        result = board.apply(op)
        results.append({
            "op": kind, "ok": result["code"] in ("OK", "MERGED"), "code": result["code"],
            **{field: result.get(field) for field in ("token", "expires", "version", "conflicts")},
        })
    return {
        "name": case["name"], "valid": True, "error": None, "results": results,
        "lease": board.lease, "fencing_token": board.fencing_token,
        "version": board.version, "doc": board.doc,
    }
