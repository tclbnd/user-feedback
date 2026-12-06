"""A one-request replay of decode iterations."""


def pages(count, unit):
    return (count + unit - 1) // unit


class Replay:
    def __init__(self, data):
        config = data["config"]
        self.total = config["total_pages"]
        self.tokens = config["tokens_per_page"]
        self.weights = {
            key: pages(rank * config["unit_weight"], config["page_size"])
            for key, rank in data["adapters"].items()
        }
        self.ranks = data["adapters"]
        self.limit = config.get("max_ticks", 1000)
        self.requests = data["requests"]
        self.result = {req["id"]: {"status": "future", "generated": 0} for req in self.requests}
        self.active = None
        self.cached = None
        self.hits = 0
        self.waits = []
        self.rows = []

    def row(self, tick):
        row = {key: [] for key in ("admitted", "decoded", "completed", "rejected", "evicted", "preempted")}
        row.update(tick=tick, ranks={})
        if self.active is not None:
            req = self.active
            req_id = req["id"]
            state = self.result[req_id]
            state["generated"] += 1
            row["decoded"].append(req_id)
            row["ranks"][self.ranks[req["adapter"]]] = 1
            if state["generated"] == req["max_new_tokens"]:
                state["status"] = "completed"
                row["completed"].append(req_id)
                self.active = None
        for req in self.requests:
            if req["arrival"] == tick:
                state = self.result[req["id"]]
                need = self.weights[req["adapter"]] + pages(req["prompt_tokens"], self.tokens)
                if need > self.total:
                    state.update(status="rejected", reason="capacity")
                    row["rejected"].append(req["id"])
                else:
                    state["status"] = "waiting"
        if self.active is None:
            for req in self.requests:
                if self.result[req["id"]]["status"] != "waiting":
                    continue
                self.active = req
                self.hits += self.cached == req["adapter"]
                self.cached = req["adapter"]
                self.result[req["id"]]["status"] = "running"
                self.waits.append(tick - req["arrival"])
                row["admitted"].append(req["id"])
                break
        kv = 0
        resident = [self.cached] if self.cached is not None else []
        weight = self.weights[self.cached] if resident else 0
        if self.active:
            req = self.active
            tokens = req["prompt_tokens"] + self.result[req["id"]]["generated"]
            kv = pages(tokens, self.tokens)
        row.update(pages={"used": weight + kv, "adapters": weight, "kv": kv,
                          "utilization": (weight + kv) / self.total},
                   resident=resident, pinned=resident if self.active else [])
        self.rows.append(row)

    def report(self):
        for tick in range(self.limit):
            if all(row["status"] in ("completed", "rejected") for row in self.result.values()):
                break
            self.row(tick)
        return {
            "ticks": self.rows,
            "requests": self.result,
            "metrics": {
                "avg_queue_delay": sum(self.waits) / len(self.waits) if self.waits else 0,
                "cache_hit_rate": self.hits / len(self.waits) if self.waits else 0,
                "evictions": 0,
                "preemptions": 0,
            },
        }


def evaluate(data):
    try:
        replay = Replay(data)
    except (KeyError, TypeError, ZeroDivisionError):
        return {"error": {"code": "BAD_FIXTURE"}}
    if any(req["adapter"] not in replay.weights for req in replay.requests):
        return {"error": {"code": "BAD_FIXTURE"}}
    return replay.report()
