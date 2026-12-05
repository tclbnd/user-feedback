"""Hash slot routing for a small Redis Cluster model."""

SLOTS = 16384


class RouteError(ValueError):
    """Input document does not follow the case schema."""


def crc16(data):
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc


def key_slot(key):
    if "{" in key and "}" in key:
        key = key[key.index("{") + 1:key.index("}")]
    return crc16(key.encode("utf-8")) % SLOTS


def expand(ranges):
    return [s for first, last in ranges or [] for s in range(first, last + 1)]


def compact(slots):
    out = []
    for s in sorted(slots):
        if out and out[-1][1] == s - 1:
            out[-1][1] = s
        else:
            out.append([s, s])
    return out


class Cluster:
    def __init__(self, nodes):
        self.epochs = {n["id"]: n.get("config_epoch", 0) for n in nodes}
        self.owner = {s: n["id"] for n in nodes for s in expand(n.get("slots"))}
        self.migrating = {}
        self.store = {}

    def command(self, node, keys):
        slot = key_slot(keys[0])
        owner = self.owner.get(slot)
        if owner != node:
            return {"reply": "MOVED", "slot": slot, "node": owner}
        return {"reply": "OK", "slot": slot, "node": node}

    def claim(self, node, epoch, slots):
        self.epochs[node] = max(self.epochs[node], epoch)
        for slot in expand(slots):
            holder = self.owner.get(slot)
            if holder is None or self.epochs[holder] <= epoch:
                self.owner[slot] = node

    def apply(self, op):
        kind = op["op"]
        if kind == "COMMAND":
            return self.command(op["node"], op["keys"])
        if kind == "MIGRATE":
            self.migrating[op["slot"]] = (self.owner[op["slot"]], op["to"])
        elif kind == "MOVEKEY":
            self.store[op["key"]] = self.migrating[key_slot(op["key"])][1]
        elif kind == "SETSLOT":
            self.migrating.pop(op["slot"], None)
            self.owner[op["slot"]] = op["node"]
        elif kind == "CLAIM":
            self.claim(op["node"], op["config_epoch"], op["slots"])
        elif kind != "ASKING":
            raise RouteError(f"unsupported op: {kind}")
        return None

    def snapshot(self):
        owned = {}
        for slot, node in self.owner.items():
            owned.setdefault(node, []).append(slot)
        return {
            "current_epoch": max(self.epochs.values()),
            "nodes": [{"id": n, "config_epoch": self.epochs[n], "slots": compact(owned.get(n, []))}
                      for n in sorted(self.epochs)],
            "migrations": [{"slot": s, "from": a, "to": b} for s, (a, b) in sorted(self.migrating.items())],
        }


def evaluate_case(payload):
    if not isinstance(payload, dict) or not payload.get("name"):
        raise RouteError("name must be a non-empty string")
    if not payload.get("nodes") or not payload.get("ops"):
        raise RouteError("nodes and ops must be non-empty lists")
    cluster = Cluster(payload["nodes"])
    replies = []
    for op in payload["ops"]:
        result = cluster.apply(op)
        if result is not None:
            replies.append(result)
    return {"name": payload["name"], "valid": True, "error": None, "replies": replies, **cluster.snapshot()}
