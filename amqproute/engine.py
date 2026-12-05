"""Replay publish / consume / ack events against a small in-memory broker."""
import re

OPS = ("publish", "consume", "ack", "nack", "reject", "tick")


class RouteError(ValueError):
    """Input document does not follow the case schema."""


def topic_matches(pattern, key):
    rx = re.escape(pattern).replace(r"\*", r"[^.]+").replace(r"\#", r".*")
    return re.fullmatch(rx, key) is not None


def headers_match(args, headers):
    hits = [headers.get(k) == v for k, v in args.items() if k != "x-match"]
    return any(hits) if args.get("x-match") == "any" else all(hits)


class Broker:
    def __init__(self, case):
        self.exchanges = {e["name"]: e["type"] for e in case["exchanges"]}
        self.queues = {q["name"]: q for q in case["queues"]}
        self.bindings = case.get("bindings", [])
        self.ready = {q: [] for q in self.queues}
        self.consumers = {}

    def route(self, exchange, key, headers):
        kind = self.exchanges[exchange]
        match = {"fanout": lambda b: True, "direct": lambda b: b.get("key", "") == key,
                 "topic": lambda b: topic_matches(b.get("key", ""), key),
                 "headers": lambda b: headers_match(b.get("args", {}), headers)}[kind]
        return sorted(b["queue"] for b in self.bindings if b["exchange"] == exchange and match(b))

    def dead_letter(self, queue, msg, reason, at, dead):
        conf = self.queues[queue]
        if not conf.get("dlx"):
            return
        deaths = msg["x_death"] + [{"queue": queue, "reason": reason, "count": 1}]
        key = conf.get("dlrk") or msg["key"]
        to = self.route(conf["dlx"], key, msg["headers"])
        for q in to:
            self.ready[q].append(dict(msg, key=key, x_death=deaths, at=at, redelivered=False))
        dead.append(dict(message=msg["id"], queue=queue, reason=reason, to=to, cycled=[], x_death=deaths))

    def expire(self, at, dead):
        for q in sorted(self.queues):
            ttl = self.queues[q].get("ttl")
            gone = [m for m in self.ready[q] if ttl and m["at"] + ttl <= at]
            self.ready[q] = [m for m in self.ready[q] if m not in gone]
            for m in gone:
                self.dead_letter(q, m, "expired", at, dead)

    def dispatch(self, out):
        for name, c in sorted(self.consumers.items(), key=lambda kv: kv[1]["queue"]):
            ready = self.ready[c["queue"]]
            while ready and (c["prefetch"] == 0 or len(c["unacked"]) < c["prefetch"]):
                msg = ready.pop(0)
                tag, c["next"] = c["next"], c["next"] + 1
                c["unacked"][tag] = msg
                out.append({"consumer": name, "tag": tag, "message": msg["id"], "queue": c["queue"],
                            "redelivered": msg["redelivered"]})

    def run(self, ev, res):
        op, at = ev["op"], ev["at"]
        if op == "tick":
            self.expire(at, res["dead"])
        elif op == "publish":
            key, headers = ev.get("key", ""), ev.get("headers", {})
            res["routed"] = self.route(ev["exchange"], key, headers)
            res["code"] = "OK" if res["routed"] else "NO_ROUTE"
            for q in res["routed"]:
                self.ready[q].append(dict(id=ev["id"], key=key, headers=headers, x_death=[], at=at, redelivered=False))
        elif op == "consume":
            self.consumers[ev["consumer"]] = dict(queue=ev["queue"], prefetch=ev.get("prefetch", 0), next=1, unacked={})
        else:
            c = self.consumers[ev["consumer"]]
            msg = c["unacked"].pop(ev["tag"], None)
            if msg is None:
                res["code"] = "PRECONDITION_FAILED"
            elif op != "ack" and ev.get("requeue", True):
                msg["redelivered"] = True
                self.ready[c["queue"]].append(msg)
            elif op != "ack":
                self.dead_letter(c["queue"], msg, "rejected", at, res["dead"])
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
