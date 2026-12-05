"""Kafka consumer group assignors, rebalance state machine and transactional LSO."""

STRATEGIES = ("range", "roundrobin", "cooperative-sticky")
EVENTS = ("join", "leave", "heartbeat", "commit", "tick")


class GroupError(ValueError):
    """Input document does not follow the case schema."""


class Reject(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------- validation helpers

def _int(value, what, minimum=0):
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise GroupError(f"{what} must be an integer >= {minimum}")
    return value


def _name(value, what):
    if not isinstance(value, str) or not value:
        raise GroupError(f"{what} must be a non-empty string")
    return value


def _topics(raw):
    if not isinstance(raw, dict) or not raw:
        raise GroupError("topics must be a non-empty object")
    return {_name(t, "topic"): _int(n, "partition count", 1) for t, n in raw.items()}


def _strategy(raw):
    if raw not in STRATEGIES:
        raise GroupError("unknown strategy")
    return raw


def _subscription(raw, topics):
    if not isinstance(raw, list) or not raw:
        raise GroupError("subscription must be a non-empty list")
    subs = sorted({_name(t, "subscription topic") for t in raw})
    if any(t not in topics for t in subs):
        raise GroupError("subscription references unknown topic")
    return subs


def _tp(raw, what):
    if not isinstance(raw, list) or len(raw) != 2:
        raise GroupError(f"{what} must be [topic, partition]")
    return (_name(raw[0], what), _int(raw[1], what))


# ---------------------------------------------------------------- assignors

def all_partitions(topics, members):
    wanted = sorted({t for m in members.values() for t in m["subscription"]})
    return [(t, p) for t in wanted for p in range(topics[t])]


def assign_range(topics, members):
    out = {m: [] for m in members}
    for topic in sorted(topics):
        consumers = sorted(m for m, info in members.items() if topic in info["subscription"])
        if not consumers:
            continue
        per, extra = divmod(topics[topic], len(consumers))
        for i, m in enumerate(consumers):
            start = per * i + min(i, extra)
            out[m].extend((topic, p) for p in range(start, start + per + (1 if i < extra else 0)))
    return out


def assign_roundrobin(topics, members):
    """Kafka RoundRobinAssignor.

    A single circular iterator over the (id-sorted) consumer list walks the
    globally (topic, partition)-sorted partitions; consumers that do not
    subscribe to the current partition's topic are skipped.  The cursor is
    *not* reset for every topic, which is what distinguishes this assignor
    from a per-topic round-robin when subscriptions are heterogeneous.
    """
    out = {m: [] for m in members}
    consumers = sorted(members)
    if not consumers:
        return out
    wanted = sorted({t for info in members.values() for t in info["subscription"]})
    idx = 0
    for topic in wanted:
        for part in range(topics[topic]):
            scanned = 0
            while scanned < len(consumers) and topic not in members[consumers[idx % len(consumers)]]["subscription"]:
                idx += 1
                scanned += 1
            if scanned == len(consumers):  # topic with no subscriber (cannot happen)
                break
            m = consumers[idx % len(consumers)]
            out[m].append((topic, part))
            idx += 1
    return out


def resolve_claims(topics, members):
    """Valid previously owned partitions, resolving conflicts KIP-429 style.

    When several members report the same partition, the claim with the largest
    ``generation`` wins; ties go to the lexicographically smaller ``id``.
    """
    owner = {}
    for m in sorted(members):
        info = members[m]
        gen = info["generation"]
        for t, p in info["owned"]:
            if t not in info["subscription"] or p >= topics[t]:
                continue
            tp = (t, p)
            prev = owner.get(tp)
            if prev is None or gen > members[prev]["generation"]:
                owner[tp] = m
    return owner


def assign_sticky(topics, members, claims):
    out = {m: [] for m in members}
    for tp, m in claims.items():
        out[m].append(tp)
    for tp in all_partitions(topics, members):
        if tp in claims:
            continue
        eligible = [m for m in members if tp[0] in members[m]["subscription"]]
        best = min(eligible, key=lambda m: (len(out[m]), m))
        out[best].append(tp)
    while True:
        moved = False
        donors = sorted(members, key=lambda m: (-len(out[m]), m))
        receivers = sorted(members, key=lambda m: (len(out[m]), m))
        for a in donors:
            for b in receivers:
                if len(out[a]) - len(out[b]) < 2:
                    continue
                movable = sorted(tp for tp in out[a] if tp[0] in members[b]["subscription"])
                if movable:
                    tp = movable[-1]
                    out[a].remove(tp)
                    out[b].append(tp)
                    moved = True
                    break
            if moved:
                break
        if not moved:
            return out


def compute(strategy, topics, members):
    claims = resolve_claims(topics, members)
    if strategy == "range":
        target = assign_range(topics, members)
    elif strategy == "roundrobin":
        target = assign_roundrobin(topics, members)
    else:
        target = assign_sticky(topics, members, claims)
    target = {m: sorted(v) for m, v in target.items()}
    owner_of = {tp: m for m, tps in target.items() for tp in tps}
    moved = sum(1 for tp, m in claims.items() if owner_of.get(tp) != m)

    if strategy != "cooperative-sticky":
        # Eager assignors revoke every partition a member currently holds before
        # handing over the freshly computed target in a single round.
        revoked = {m: sorted(set(members[m]["owned"])) for m in members}
        assignment = {m: list(target[m]) for m in members}
        pending = {m: [] for m in members}
        followup = False
    else:
        # KIP-429 incremental cooperative rebalancing, two phases per movement:
        #   * a member revokes partitions that left its target set;
        #   * a partition moving between members is *not* handed to its new
        #     owner in this round (it stays ``pending``) because the current
        #     owner must first observe the revocation, otherwise two instances
        #     would consume the same partition concurrently.
        revoked = {m: sorted(set(members[m]["owned"]) - set(target[m])) for m in members}
        assignment = {}
        pending = {}
        for m in members:
            incoming, kept = [], []
            for tp in target[m]:
                if tp in claims and claims[tp] != m:
                    incoming.append(tp)
                else:
                    kept.append(tp)
            assignment[m] = sorted(kept)
            pending[m] = sorted(incoming)
        followup = any(pending[m] for m in members)

    return {"assignment": assignment, "revoked": revoked, "pending": pending,
            "followup_required": followup, "moved": moved}


def _jsonify(result):
    out = dict(result)
    for key in ("assignment", "revoked", "pending"):
        out[key] = {m: [list(tp) for tp in result[key][m]] for m in sorted(result[key])}
    return out


def op_assign(op):
    strategy = _strategy(op.get("strategy"))
    topics = _topics(op.get("topics"))
    raw = op.get("members")
    if not isinstance(raw, list) or not raw:
        raise GroupError("members must be a non-empty list")
    members = {}
    for m in raw:
        if not isinstance(m, dict):
            raise GroupError("member must be an object")
        mid = _name(m.get("id"), "member.id")
        if mid in members:
            raise GroupError("duplicate member id")
        owned = m.get("owned", [])
        if not isinstance(owned, list):
            raise GroupError("member.owned must be a list")
        gen = m.get("generation", -1)
        if not isinstance(gen, int) or isinstance(gen, bool) or gen < -1:
            raise GroupError("member.generation must be an integer >= -1")
        members[mid] = {"subscription": _subscription(m.get("subscription"), topics),
                        "owned": [_tp(x, "owned partition") for x in owned], "generation": gen}
    return _jsonify(compute(strategy, topics, members))


# ---------------------------------------------------------------- group state machine

class Group:
    def __init__(self, strategy, topics, timeout):
        self.strategy = strategy
        self.topics = topics
        self.timeout = timeout
        self.generation = 0
        self.members = {}
        self.assignment = {}
        self.committed = {}
        self.now = 0

    def rebalance(self):
        if not self.members:
            self.generation += 1
            self.assignment = {}
            return 1
        # Eager assignors settle in one round.  Cooperative assignors may need a
        # second round: the first round revokes partitions that changed owner and
        # leaves the incoming partitions in ``pending``; once the revoking members
        # acknowledge (their owned set shrinks to the kept partitions) the second
        # round hands the pending partitions to their new owners.
        count = 0
        total = sum(self.topics.values())
        guard = 2 * total + 2
        while True:
            self.generation += 1
            count += 1
            view = {m: {"subscription": info["subscription"], "owned": self.assignment.get(m, []),
                        "generation": self.generation - 1} for m, info in self.members.items()}
            res = compute(self.strategy, self.topics, view)
            self.assignment = {m: list(v) for m, v in res["assignment"].items()}
            for m in self.members:
                self.assignment.setdefault(m, [])
            if not res["followup_required"] or count >= guard:
                return count

    def expire(self, now):
        # A member is removed as soon as the session timeout has elapsed, i.e.
        # when ``last_activity + session_timeout_ms <= now`` (KIP-62 liveness).
        gone = sorted(m for m, info in self.members.items() if info["heartbeat"] + self.timeout <= now)
        for m in gone:
            del self.members[m]
            self.assignment.pop(m, None)
        return gone

    def check_member(self, ev):
        # Kafka coordinator validation order: the member must exist before the
        # generation is checked, hence UNKNOWN_MEMBER_ID takes precedence over
        # ILLEGAL_GENERATION.
        mid = _name(ev.get("member"), "event.member")
        if mid not in self.members:
            raise Reject("UNKNOWN_MEMBER_ID")
        gen = _int(ev.get("generation"), "event.generation")
        if gen != self.generation:
            raise Reject("ILLEGAL_GENERATION")
        return mid

    def handle(self, ev):
        if not isinstance(ev, dict) or ev.get("type") not in EVENTS:
            raise GroupError("unknown event type")
        now = _int(ev.get("now"), "event.now")
        if now < self.now:
            raise GroupError("event.now must not decrease")
        self.now = now
        kind = ev["type"]
        offsets = None
        if kind == "commit":
            raw = ev.get("offsets")
            if not isinstance(raw, list) or not raw:
                raise GroupError("offsets must be a non-empty list")
            offsets = []
            for x in raw:
                if not isinstance(x, list) or len(x) != 3:
                    raise GroupError("offset entry must be [topic, partition, offset]")
                offsets.append((_tp(x[:2], "offset entry"), _int(x[2], "offset")))
        subs = _subscription(ev.get("subscription"), self.topics) if kind == "join" else None
        result = {"type": kind, "ok": True, "error_code": None, "expired": self.expire(now), "rebalances": 0}
        if result["expired"]:
            result["rebalances"] += self.rebalance()
        try:
            if kind == "join":
                mid = _name(ev.get("member"), "event.member")
                info = self.members.get(mid)
                if info is None or info["subscription"] != subs:
                    self.members[mid] = {"subscription": subs, "heartbeat": now}
                    result["rebalances"] += self.rebalance()
                else:
                    info["heartbeat"] = now
            elif kind == "leave":
                mid = _name(ev.get("member"), "event.member")
                if mid not in self.members:
                    raise Reject("UNKNOWN_MEMBER_ID")
                del self.members[mid]
                self.assignment.pop(mid, None)
                result["rebalances"] += self.rebalance()
            elif kind == "heartbeat":
                mid = self.check_member(ev)
                self.members[mid]["heartbeat"] = now
            elif kind == "commit":
                mid = self.check_member(ev)
                owned = set(self.assignment.get(mid, []))
                if any(tp not in owned for tp, _ in offsets):
                    raise Reject("PARTITION_NOT_ASSIGNED")
                for tp, off in offsets:
                    self.committed[tp] = off
                self.members[mid]["heartbeat"] = now
        except Reject as exc:
            result.update(ok=False, error_code=exc.code)
        result["generation"] = self.generation
        return result


def op_group(op):
    strategy = _strategy(op.get("strategy"))
    topics = _topics(op.get("topics"))
    timeout = _int(op.get("session_timeout_ms", 10000), "session_timeout_ms", 1)
    events = op.get("events")
    if not isinstance(events, list) or not events:
        raise GroupError("events must be a non-empty list")
    g = Group(strategy, topics, timeout)
    results = [g.handle(ev) for ev in events]
    return {"events": results, "generation": g.generation, "members": sorted(g.members),
            "assignment": {m: [list(tp) for tp in sorted(g.assignment.get(m, []))] for m in sorted(g.members)},
            "committed": [[t, p, off] for (t, p), off in sorted(g.committed.items())]}


# ---------------------------------------------------------------- transactional read isolation

def op_lso(op):
    hw = _int(op.get("high_watermark"), "high_watermark")
    raw = op.get("records")
    if not isinstance(raw, list):
        raise GroupError("records must be a list")
    last = -1
    open_txn = {}
    txns = []
    owner = {}
    for r in raw:
        if not isinstance(r, dict):
            raise GroupError("record must be an object")
        off = _int(r.get("offset"), "record.offset")
        if off <= last:
            raise GroupError("record offsets must be strictly increasing")
        last = off
        kind = r.get("kind", "data")
        if kind not in ("data", "commit", "abort"):
            raise GroupError("record.kind must be data, commit or abort")
        transactional = r.get("transactional", kind != "data")
        if not isinstance(transactional, bool):
            raise GroupError("record.transactional must be a boolean")
        if not transactional:
            if kind != "data":
                raise GroupError("control records are always transactional")
            continue
        pid = _int(r.get("pid"), "record.pid")
        if kind == "data":
            if pid not in open_txn:
                open_txn[pid] = {"pid": pid, "first_offset": off, "end": None, "result": None}
                txns.append(open_txn[pid])
            owner[off] = open_txn[pid]
        else:
            txn = open_txn.pop(pid, None)
            if txn is None:
                raise GroupError("control record without open transaction")
            txn["end"], txn["result"] = off, kind
    if hw > last + 1:
        raise GroupError("high_watermark beyond log end")

    def completed(txn):
        # A transaction is only complete once its commit/abort control record
        # itself is below the high watermark (KIP-98 replay semantics).
        return txn["end"] is not None and txn["end"] < hw

    unstable = [t["first_offset"] for t in txns if not completed(t)]
    lso = min(unstable + [hw])
    data = [r for r in raw if r.get("kind", "data") == "data"]
    uncommitted = [r["offset"] for r in data if r["offset"] < hw]
    committed = []
    for r in data:
        off = r["offset"]
        if off >= lso:
            continue
        txn = owner.get(off)
        if txn is not None and txn["result"] == "abort" and completed(txn):
            continue
        committed.append(off)
    aborted = [{"pid": t["pid"], "first_offset": t["first_offset"]} for t in txns
               if t["result"] == "abort" and completed(t) and t["first_offset"] < lso]
    return {"high_watermark": hw, "lso": lso, "read_committed": committed, "read_uncommitted": uncommitted,
            "aborted_transactions": aborted}


# ---------------------------------------------------------------- dispatch

OPS = {"assign": op_assign, "group": op_group, "lso": op_lso}


def run_operation(op):
    if not isinstance(op, dict) or op.get("op") not in OPS:
        raise GroupError("unknown operation")
    return {"op": op["op"], "ok": True, "error_code": None, **OPS[op["op"]](op)}


def evaluate_case(payload):
    if not isinstance(payload, dict):
        raise GroupError("case must be an object")
    name = payload.get("name")
    ops = payload.get("operations")
    if not isinstance(name, str) or not name:
        raise GroupError("name must be a non-empty string")
    if not isinstance(ops, list) or not ops:
        raise GroupError("operations must be a non-empty list")
    return {"name": name, "valid": True, "error": None, "results": [run_operation(o) for o in ops]}
