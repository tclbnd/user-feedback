"""Replay publish / consume / ack events against a small in-memory broker."""

OPS = ("publish", "consume", "ack", "nack", "reject", "tick")


class RouteError(ValueError):
    """Input document does not follow the case schema."""


def topic_matches(pattern, key):
    """AMQP 0-9-1 topic matching.

    ``*`` matches exactly one word, ``#`` matches zero or more words; words
    are separated by dots. A regex that turns ``#`` into ``.*`` cannot
    express "zero words", so matching is done on the split word sequences.
    """
    p_words, k_words = pattern.split("."), key.split(".")
    # dp[j] is True when the first i pattern words cover the first j key words.
    dp = [True] + [False] * len(k_words)
    for word in p_words:
        nxt = [False] * (len(k_words) + 1)
        for j in range(len(k_words) + 1):
            if word == "#":
                # Zero words (nxt[j-1]-style carry) or consume one more word.
                nxt[j] = dp[j] or (j > 0 and nxt[j - 1])
            elif word == "*":
                nxt[j] = j > 0 and dp[j - 1] and k_words[j - 1] != ""
            else:
                nxt[j] = j > 0 and dp[j - 1] and k_words[j - 1] == word
        dp = nxt
    return dp[len(k_words)]


def headers_match(args, headers):
    hits = [headers.get(k) == v for k, v in args.items() if k != "x-match"]
    return any(hits) if args.get("x-match") == "any" else all(hits)


def bump_x_death(history, queue, reason):
    """Prepend an x-death entry, merging queue/reason per RabbitMQ DLX rules."""
    for i, entry in enumerate(history):
        if entry["queue"] == queue and entry["reason"] == reason:
            merged = {"queue": queue, "reason": reason, "count": entry["count"] + 1}
            return [merged] + history[:i] + history[i + 1:]
    return [{"queue": queue, "reason": reason, "count": 1}] + history


class Broker:
    def __init__(self, case):
        self.exchanges = {e["name"]: e["type"] for e in case["exchanges"]}
        self.queues = {q["name"]: q for q in case["queues"]}
        self.bindings = case.get("bindings", [])
        self.ready = {q: [] for q in self.queues}
        self.consumers = {}
        # Broker-wide monotonic enqueue order, used to restore requeue position.
        self.seq = 0

    def route(self, exchange, key, headers):
        kind = self.exchanges[exchange]
        match = {"fanout": lambda b: True, "direct": lambda b: b.get("key", "") == key,
                 "topic": lambda b: topic_matches(b.get("key", ""), key),
                 "headers": lambda b: headers_match(b.get("args", {}), headers)}[kind]
        # AMQP: one queue receives a single copy even when several bindings match.
        targets = {b["queue"] for b in self.bindings if b["exchange"] == exchange and match(b)}
        return sorted(targets)

    def enqueue(self, queue, msg, at):
        """New enqueue: fresh sequence number, TTL clock starts now."""
        msg = dict(msg)
        msg["seq"] = self.seq
        self.seq += 1
        msg["at"] = at
        self.ready[queue].append(msg)

    def requeue(self, queue, msg):
        """Put an unacked message back at its original enqueue position."""
        ready = self.ready[queue]
        pos = 0
        while pos < len(ready) and ready[pos]["seq"] < msg["seq"]:
            pos += 1
        ready.insert(pos, msg)

    def dead_letter(self, queue, msg, reason, at, dead):
        conf = self.queues[queue]
        if not conf.get("dlx"):
            return
        deaths = bump_x_death(msg["x_death"], queue, reason)
        # dlrk null (or absent) keeps the current routing key; an explicit
        # dlrk, including the empty string, overrides it.
        key = msg["key"] if conf.get("dlrk") is None else conf["dlrk"]
        targets = self.route(conf["dlx"], key, msg["headers"])
        cycled = [q for q in targets
                  if any(entry["queue"] == q for entry in deaths)]
        to = [q for q in targets if q not in cycled]
        for q in to:
            self.enqueue(q, dict(msg, key=key, x_death=deaths, redelivered=False), at)
        dead.append({"message": msg["id"], "queue": queue, "reason": reason,
                     "to": to, "cycled": cycled, "x_death": deaths})

    def expire(self, at, dead):
        for q in sorted(self.queues):
            ttl = self.queues[q].get("ttl")
            if not ttl:
                continue
            remaining = []
            for m in self.ready[q]:
                if m["at"] + ttl <= at:
                    self.dead_letter(q, m, "expired", at, dead)
                else:
                    remaining.append(m)
            self.ready[q] = remaining

    def dispatch(self, out):
        for name, c in sorted(self.consumers.items(), key=lambda kv: (kv[1]["queue"], kv[0])):
            ready = self.ready[c["queue"]]
            while ready and (c["prefetch"] == 0 or len(c["unacked"]) < c["prefetch"]):
                msg = ready.pop(0)
                tag, c["next"] = c["next"], c["next"] + 1
                c["unacked"][tag] = msg
                out.append({"consumer": name, "tag": tag, "message": msg["id"], "queue": c["queue"],
                            "redelivered": msg["redelivered"]})

    def settle(self, c, op, tag, multiple, requeue, at, res):
        tags = sorted(t for t in c["unacked"] if t <= tag) if multiple else [tag]
        for t in tags:
            msg = c["unacked"].pop(t)
            if op == "ack":
                continue
            if requeue:
                msg["redelivered"] = True
                self.requeue(c["queue"], msg)
            else:
                self.dead_letter(c["queue"], msg, "rejected", at, res["dead"])

    def run(self, ev, res):
        op, at = ev["op"], ev["at"]
        # Every event reaps expired messages before executing, per the README
        # event order: expiry -> op -> delivery.
        self.expire(at, res["dead"])
        if op == "tick":
            pass
        elif op == "publish":
            key, headers = ev.get("key", ""), ev.get("headers", {})
            res["routed"] = self.route(ev["exchange"], key, headers)
            res["code"] = "OK" if res["routed"] else "NO_ROUTE"
            for q in res["routed"]:
                self.enqueue(q, dict(id=ev["id"], key=key, headers=headers,
                                     x_death=[], redelivered=False), at)
        elif op == "consume":
            self.consumers[ev["consumer"]] = dict(queue=ev["queue"], prefetch=ev.get("prefetch", 0),
                                                  next=1, unacked={})
        else:
            c = self.consumers[ev["consumer"]]
            tag = ev["tag"]
            if tag not in c["unacked"]:
                # Unknown delivery tag: PRECONDITION_FAILED, no state change.
                res["code"] = "PRECONDITION_FAILED"
            else:
                multiple = bool(ev.get("multiple", False))
                requeue = ev.get("requeue", True)
                self.settle(c, op, tag, multiple, requeue, at, res)
        self.dispatch(res["deliveries"])


def evaluate_case(case):
    if not isinstance(case, dict) or not case.get("name") or not case.get("events"):
        raise RouteError("case needs a non-empty name and events")
    broker = Broker(case)
    results = []
    for ev in case["events"]:
        if ev.get("op") not in OPS:
            raise RouteError(f"unknown op {ev.get('op')!r}")
        res = {"op": ev["op"], "code": "OK", "routed": None, "deliveries": [], "dead": []}
        broker.run(ev, res)
        results.append(res)
    queues = []
    for q in sorted(broker.queues):
        unacked = sorted((t, m["id"]) for c in broker.consumers.values() if c["queue"] == q
                         for t, m in c["unacked"].items())
        queues.append({"name": q, "ready": [m["id"] for m in broker.ready[q]], "unacked": [m for _, m in unacked]})
    return {"name": case["name"], "valid": True, "error": None, "results": results, "queues": queues}
