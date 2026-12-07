"""In-memory blackboard with a single lease, fencing tokens and snapshots.

The lease follows the fencing-token advice from Kleppmann's
"How to do distributed locking": every successful acquisition or handoff
rotates a monotonically increasing token, and stale tokens are rejected
before any mutation.  Stale edits are reconciled against the retained
history via a recursive three-way merge (RFC 7396 semantics); spots that a
human must adjudicate are reported as RFC 6901 JSON Pointers.
"""
import copy

DEFAULT_TTL = 30
OPS = ("ACQUIRE", "RENEW", "RELEASE", "TRANSFER", "WRITE")
_OK_CODES = ("OK", "MERGED")
_RESULT_FIELDS = ("token", "expires", "version", "conflicts")
_ALLOWED_FIELDS = {
    "ACQUIRE": {"op", "agent", "now", "ttl"},
    "RENEW": {"op", "agent", "now", "token", "ttl"},
    "RELEASE": {"op", "agent", "now", "token"},
    "TRANSFER": {"op", "agent", "now", "token", "to", "ttl"},
    "WRITE": {"op", "agent", "now", "token", "base_version", "doc", "merge"},
}


class BoardError(ValueError):
    """Invalid operation document."""


def _is_int(value):
    """JSON integer check: booleans are not integers."""
    return isinstance(value, int) and not isinstance(value, bool)


def _escape_token(key):
    """Escape an object member for an RFC 6901 JSON Pointer reference token."""
    return str(key).replace("~", "~0").replace("/", "~1")


def three_way_merge(base, ours, theirs, pointer=""):
    """Recursively merge ``theirs`` into ``ours`` using ``base`` as ancestor.

    Nested objects recurse (RFC 7396 patch semantics); any other value is
    treated atomically.  A member changed on both sides to different values
    is a conflict and its RFC 6901 pointer is recorded.  Conflicting members
    keep the current value, so the caller can reject the write while the
    board document stays untouched.
    """
    if isinstance(base, dict) and isinstance(ours, dict) and isinstance(theirs, dict):
        merged, conflicts = {}, []
        for key in dict.fromkeys([*ours, *theirs]):
            child = pointer + "/" + _escape_token(key)
            before, current, incoming = base.get(key), ours.get(key), theirs.get(key)
            if current == before:
                value = incoming                      # only the editor changed it
            elif incoming == before or incoming == current:
                value = current                       # no-op edit, or identical change
            elif (isinstance(before, dict) and isinstance(current, dict)
                  and isinstance(incoming, dict)):
                nested, nested_conflicts = three_way_merge(before, current, incoming, child)
                conflicts.extend(nested_conflicts)
                value = nested
            else:
                conflicts.append(child)               # both sides diverged: human review
                value = current
            if value is not None:
                merged[key] = value
        return merged, conflicts
    if base == ours:
        return copy.deepcopy(theirs), []
    if theirs == base or theirs == ours:
        return copy.deepcopy(ours), []
    return copy.deepcopy(ours), [pointer or "/"]


def _validate_case(case):
    if not isinstance(case, dict):
        raise BoardError("case must be an object")
    name = case.get("name")
    if not isinstance(name, str) or not name:
        raise BoardError("name must be a non-empty string")
    operations = case.get("operations")
    if not isinstance(operations, list) or not operations:
        raise BoardError("operations must be a non-empty array")
    if set(case) - {"name", "doc", "operations"}:
        raise BoardError("case contains unknown fields")
    doc = case.get("doc", {})
    if not isinstance(doc, dict):
        raise BoardError("doc must be a JSON object")
    last_now = None
    for index, op in enumerate(operations):
        if not isinstance(op, dict):
            raise BoardError(f"operation {index} must be an object")
        kind = op.get("op")
        if kind not in OPS:
            raise BoardError(f"unknown op {kind!r}")
        if set(op) - _ALLOWED_FIELDS[kind]:
            raise BoardError(f"operation {index} contains unknown fields")
        agent = op.get("agent")
        if not isinstance(agent, str) or not agent:
            raise BoardError(f"operation {index}: agent must be a non-empty string")
        now = op.get("now")
        if not _is_int(now) or now < 0:
            raise BoardError(f"operation {index}: now must be a non-negative integer")
        if last_now is not None and now < last_now:
            raise BoardError(f"operation {index}: now must be non-decreasing")
        last_now = now
        if "ttl" in op and (not _is_int(op["ttl"]) or op["ttl"] <= 0):
            raise BoardError(f"operation {index}: ttl must be a positive integer")
        if kind != "ACQUIRE":
            if "token" not in op:
                raise BoardError(f"operation {index}: token is required")
            if not _is_int(op["token"]) or op["token"] <= 0:
                raise BoardError(f"operation {index}: token must be a positive integer")
        if kind == "WRITE":
            if "base_version" not in op:
                raise BoardError(f"operation {index}: base_version is required")
            base_version = op["base_version"]
            if not _is_int(base_version) or base_version < 0:
                raise BoardError(f"operation {index}: base_version must be a non-negative integer")
            if "doc" not in op or not isinstance(op["doc"], dict):
                raise BoardError(f"operation {index}: doc must be a JSON object")
            if "merge" in op and not isinstance(op["merge"], bool):
                raise BoardError(f"operation {index}: merge must be a boolean")
        if kind == "TRANSFER":
            target = op.get("to")
            if not isinstance(target, str) or not target:
                raise BoardError(f"operation {index}: to must be a non-empty string")
    return name, doc, operations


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

    def _expire_if_needed(self, now):
        # Lease validity is the half-open interval [acquire, acquire+ttl).
        if self.lease is not None and now >= self.lease["expires"]:
            self.lease = None

    def _mint_lease(self, agent, now, ttl):
        self.fencing_token += 1
        expires = now + ttl
        self.lease = {"agent": agent, "token": self.fencing_token, "expires": expires}
        return {"code": "OK", "token": self.fencing_token, "expires": expires}

    def apply(self, op):
        kind, agent, now = op["op"], op["agent"], op["now"]
        self._expire_if_needed(now)
        if kind == "ACQUIRE":
            if self.lease and self.lease["agent"] != agent:
                return {"code": "LEASE_HELD"}
            return self._mint_lease(agent, now, op.get("ttl", DEFAULT_TTL))
        if self.lease is None:
            return {"code": "NO_LEASE"}
        token = op.get("token")
        if token is not None and token < self.fencing_token:
            # Stale fencing token: the resource rejects writes from a
            # superseded lease before checking the holder identity.
            return {"code": "STALE_FENCING_TOKEN"}
        if self.lease["agent"] != agent:
            return {"code": "NOT_HOLDER"}
        if token != self.lease["token"]:
            # Covers stale tokens already rotated away and tokens that were
            # never issued to this lease: only the current holder token acts.
            return {"code": "STALE_FENCING_TOKEN"}
        if kind == "TRANSFER":
            return self._mint_lease(op["to"], now, op.get("ttl", DEFAULT_TTL))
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
        if base > self.version:
            return {"code": "BAD_VERSION"}
        incoming = op["doc"]
        code = "OK"
        if base != self.version:
            if not op.get("merge", True):
                return {"code": "VERSION_CONFLICT"}
            incoming, conflicts = three_way_merge(self.history[base], self.doc, incoming)
            conflicts = sorted(set(conflicts))
            if conflicts:
                # Keep the current document; tell collaborators where to look.
                return {"code": "CONFLICT", "conflicts": conflicts}
            code = "MERGED"
        self.history[self.version + 1] = copy.deepcopy(incoming)
        return {"code": code, "version": self.version}


def evaluate_case(case):
    name, doc, operations = _validate_case(case)
    board = Board(doc)
    results = []
    for op in operations:
        kind = op["op"]
        result = board.apply(op)
        results.append({
            "op": kind, "ok": result["code"] in _OK_CODES, "code": result["code"],
            **{field: result.get(field) for field in _RESULT_FIELDS},
        })
    return {
        "name": name, "valid": True, "error": None, "results": results,
        "lease": board.lease, "fencing_token": board.fencing_token,
        "version": board.version, "doc": board.doc,
    }
