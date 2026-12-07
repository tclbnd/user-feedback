"""Working-memory replay for simple order rules."""


def error(code):
    return {"error": {"code": code}}


def match(pattern, fact):
    if fact["kind"] != pattern["kind"]:
        return None
    fields = dict(fact["attrs"], **{"@id": fact["id"]})
    bindings = {}
    for field, value in pattern.get("where", {}).items():
        if field not in fields:
            return None
        if isinstance(value, str) and value.startswith("$"):
            bindings[value] = fields[field]
        elif fields[field] != value:
            return None
    return bindings


class Replay:
    def __init__(self, rules):
        self.rules = rules
        self.facts = {}
        self.clock = 0
        self.fired = []

    def change(self, op, env=None):
        env = env or {}
        fact_id = env.get(op["id"], op["id"])
        verb = op["op"]
        if verb == "retract":
            self.facts.pop(fact_id, None)
            return
        attrs = {key: env.get(value, value) for key, value in op.get("attrs", {}).items()}
        if verb == "modify":
            old = self.facts[fact_id]
            kind, attrs = old["kind"], {**old["attrs"], **attrs}
        else:
            kind = op["kind"]
        self.clock += 1
        self.facts[fact_id] = {
            "id": fact_id, "kind": kind, "attrs": attrs, "recency": self.clock,
        }

    def run(self):
        for rule in self.rules:
            pattern = rule["when"][0]
            for fact in list(self.facts.values()):
                env = match(pattern, fact)
                if env is None:
                    continue
                fact_id = fact["id"]
                self.fired.append({
                    "rule": rule["id"], "facts": [fact_id], "recency": [fact["recency"]],
                })
                for action in rule.get("then", []):
                    self.change(action, env)

    def stats(self):
        items = tokens = 0
        for rule in self.rules:
            pattern = rule["when"][0]
            for fact in self.facts.values():
                if match(pattern, fact) is not None:
                    tokens += 1
                if fact["kind"] == pattern["kind"] and all(
                    isinstance(value, str) and value.startswith("$")
                    or field in fact["attrs"] and fact["attrs"][field] == value
                    for field, value in pattern.get("where", {}).items()
                ):
                    items += 1
        return {
            "alpha_nodes": len(self.rules),
            "alpha_items": items,
            "alpha_checks": self.clock,
            "beta_nodes": len(self.rules),
            "beta_tokens": tokens,
        }

    def result(self):
        return {
            "fired": self.fired,
            "facts": [self.facts[key] for key in sorted(self.facts)],
            "stats": self.stats(),
        }


def evaluate(data):
    try:
        replay = Replay(data["rules"])
        for op in data["ops"]:
            if op["op"] == "run":
                replay.run()
            else:
                replay.change(op)
        return replay.result()
    except (KeyError, TypeError, IndexError):
        return error("BAD_FIXTURE")
