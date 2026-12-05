"""Hash slot routing for a small Redis Cluster model.

Routing semantics follow the Redis Cluster Specification (key
distribution / hash tags, MOVED vs ASK redirection, ASKING, multiple
keys / CROSSSLOT, resharding and configuration epoch propagation),
adapted to the JSON replay contract described in ``README.md``.
"""

import re

SLOTS = 16384
NODE_ID_RE = re.compile(r"[0-9a-f]{40}\Z")

OP_KINDS = {
    "COMMAND",
    "ASKING",
    "MIGRATE",
    "MOVEKEY",
    "SETSLOT",
    "CLAIM",
}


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
    """Return the Redis Cluster hash slot of ``key``.

    Hash-tag extraction mirrors ``keyHashSlot`` from Redis: the first
    ``{`` opens the tag and the first ``}`` strictly after it closes it.
    When there is no closing brace, or the braces are empty (``{}``),
    the whole key is hashed.  The CRC16 input is the UTF-8 encoding of
    the hashed substring.
    """
    if not isinstance(key, str):
        raise RouteError("key must be a string")
    open_at = key.find("{")
    if open_at != -1:
        close_at = key.find("}", open_at + 1)
        if close_at != -1 and close_at > open_at + 1:
            key = key[open_at + 1:close_at]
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


def _is_int(value):
    # bool is a subclass of int but is not a valid epoch/slot value.
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_range(rng, where):
    if not isinstance(rng, list) or len(rng) != 2 or not all(_is_int(x) for x in rng):
        raise RouteError(f"{where} must be a [first, last] pair of integers")
    first, last = rng
    if not 0 <= first <= last < SLOTS:
        raise RouteError(f"{where} {rng!r} is outside 0..{SLOTS - 1} or reversed")
    return [first, last]


def _validate_ranges(value, where):
    if not isinstance(value, list):
        raise RouteError(f"{where} must be a list of [first, last] ranges")
    return [_validate_range(rng, where) for rng in value]


def _validate_slot(value, where):
    if not _is_int(value) or not 0 <= value < SLOTS:
        raise RouteError(f"{where} must be an integer slot in 0..{SLOTS - 1}")
    return value


def _validate_nodes(nodes):
    if not isinstance(nodes, list) or not nodes:
        raise RouteError("nodes must be a non-empty list")
    normalized = []
    seen_ids = set()
    seen_slots = set()
    for index, node in enumerate(nodes):
        where = f"nodes[{index}]"
        if not isinstance(node, dict):
            raise RouteError(f"{where} must be an object")
        node_id = node.get("id")
        if not isinstance(node_id, str) or not NODE_ID_RE.match(node_id):
            raise RouteError(f"{where}.id must be a unique 40-char lowercase hex string")
        if node_id in seen_ids:
            raise RouteError(f"duplicate node id: {node_id}")
        seen_ids.add(node_id)
        epoch = node.get("config_epoch", 0)
        if not _is_int(epoch) or epoch < 0:
            raise RouteError(f"{where}.config_epoch must be a non-negative integer")
        ranges = _validate_ranges(node.get("slots", []), f"{where}.slots")
        for slot in expand(ranges):
            if slot in seen_slots:
                raise RouteError(f"slot {slot} is declared by more than one node")
            seen_slots.add(slot)
        normalized.append({"id": node_id, "config_epoch": epoch, "slots": ranges})
    return normalized


def _validate_ops(ops, node_ids):
    if not isinstance(ops, list) or not ops:
        raise RouteError("ops must be a non-empty list")
    for index, op in enumerate(ops):
        where = f"ops[{index}]"
        if not isinstance(op, dict):
            raise RouteError(f"{where} must be an object")
        kind = op.get("op")
        if kind not in OP_KINDS:
            raise RouteError(f"{where}.op must be one of {sorted(OP_KINDS)}")

        def require_node(field):
            node_id = op.get(field)
            if not isinstance(node_id, str) or node_id not in node_ids:
                raise RouteError(f"{where}.{field} must reference a declared node")
            return node_id

        if kind == "COMMAND":
            require_node("node")
            keys = op.get("keys")
            if not isinstance(keys, list) or not keys or not all(isinstance(k, str) for k in keys):
                raise RouteError(f"{where}.keys must be a non-empty list of strings")
        elif kind == "ASKING":
            require_node("node")
        elif kind == "MIGRATE":
            _validate_slot(op.get("slot"), f"{where}.slot")
            require_node("to")
        elif kind == "MOVEKEY":
            if not isinstance(op.get("key"), str):
                raise RouteError(f"{where}.key must be a string")
        elif kind == "SETSLOT":
            _validate_slot(op.get("slot"), f"{where}.slot")
            require_node("node")
        elif kind == "CLAIM":
            require_node("node")
            epoch = op.get("config_epoch")
            if not _is_int(epoch) or epoch < 0:
                raise RouteError(f"{where}.config_epoch must be a non-negative integer")
            _validate_ranges(op.get("slots", []), f"{where}.slots")


class Cluster:
    def __init__(self, nodes, keys=()):
        self.epochs = {n["id"]: n.get("config_epoch", 0) for n in nodes}
        self.owner = {}
        for node in nodes:
            for slot in expand(node.get("slots", [])):
                self.owner[slot] = node["id"]
        # slot -> (migrating source id, importing destination id)
        self.migrating = {}
        # key -> id of the node currently holding the key
        self.store = {}
        for key in keys:
            self.store[key] = self.owner.get(key_slot(key))
        # One-shot ASKING permission tokens: node id -> True.
        self.asking = {}
        # The contract requires epoch conflict resolution at construction.
        self.resolve_epoch_conflicts()

    def resolve_epoch_conflicts(self):
        """Make every node config epoch distinct.

        Epoch collision groups are processed from the lowest epoch
        upwards.  Within a collision group the lexicographically smallest
        node id keeps the epoch (mirroring the Redis config-epoch conflict
        rule); every other colliding node is bumped to a fresh epoch above
        the current cluster maximum.  The scan repeats until no collision
        remains, so bumps that cascade into higher groups are handled.
        """
        while True:
            groups = {}
            for node_id, epoch in self.epochs.items():
                groups.setdefault(epoch, []).append(node_id)
            collisions = sorted(
                ((epoch, sorted(node_ids)) for epoch, node_ids in groups.items()
                 if len(node_ids) > 1),
                key=lambda item: item[0],
            )
            if not collisions:
                return
            for _epoch, node_ids in collisions:
                for node_id in node_ids[1:]:
                    self.epochs[node_id] = max(self.epochs.values()) + 1

    @staticmethod
    def _reply(reply, slot, node):
        return {"reply": reply, "slot": slot, "node": node}

    def command(self, node, keys):
        slots = [key_slot(key) for key in keys]
        slot = slots[0]
        if any(other != slot for other in slots[1:]):
            # All keys of a multi-key command must share one hash slot.
            return self._reply("CROSSSLOT", None, None)

        # ASKING authorizes exactly the next command on that node.
        asking = self.asking.pop(node, False)

        owner = self.owner.get(slot)
        if owner is None:
            # No master claims the slot (cluster configuration is incomplete).
            return self._reply("CLUSTERDOWN", slot, None)

        migration = self.migrating.get(slot)

        if node == owner:
            # The request reached the slot's canonical owner.  While the
            # slot is MIGRATING away from this node, keys already moved to
            # the destination are no longer local: a single such key gets
            # an ASK redirect, a multi-key command spanning the move gets
            # TRYAGAIN (the rehash is unstable for the whole command).
            if migration is not None and migration[0] == node:
                target = migration[1]
                all_local = all(self.store.get(key) == node for key in keys)
                if not all_local:
                    if len(keys) > 1:
                        return self._reply("TRYAGAIN", slot, None)
                    return self._reply("ASK", slot, target)
            return self._reply("OK", slot, node)

        # The request reached a node that is not the canonical owner.
        if asking and migration is not None and migration[1] == node:
            # The client retried with ASKING at the IMPORTING destination;
            # the destination may serve this one request without owning
            # the slot in the propagated configuration yet.
            return self._reply("OK", slot, node)

        # Ordinary stale-topology access: permanent MOVED to the owner.
        return self._reply("MOVED", slot, owner)

    def claim(self, node, epoch, slots):
        # A heartbeat announces the node's current config epoch; epochs are
        # monotonic, so a stale (lower) announcement never lowers it.
        if epoch > self.epochs[node]:
            self.epochs[node] = epoch
        for slot in expand(slots):
            holder = self.owner.get(slot)
            if holder is None or self.epochs[holder] <= epoch:
                self.owner[slot] = node

    def apply(self, op):
        kind = op["op"]
        if kind == "COMMAND":
            return self.command(op["node"], op["keys"])
        if kind == "ASKING":
            self.asking[op["node"]] = True
            return None
        if kind == "MIGRATE":
            slot = op["slot"]
            if slot not in self.owner:
                raise RouteError(f"MIGRATE slot {slot} has no owner")
            if slot in self.migrating:
                raise RouteError(f"MIGRATE slot {slot} is already migrating")
            self.migrating[slot] = (self.owner[slot], op["to"])
            return None
        if kind == "MOVEKEY":
            key = op["key"]
            slot = key_slot(key)
            migration = self.migrating.get(slot)
            if migration is None:
                raise RouteError(f"MOVEKEY key {key!r} hashes to slot {slot}, "
                                 "which is not migrating")
            self.store[key] = migration[1]
            return None
        if kind == "SETSLOT":
            slot = op["slot"]
            # CLUSTER SETSLOT <slot> NODE <node> completes the handover and
            # clears the MIGRATING/IMPORTING state.
            self.migrating.pop(slot, None)
            self.owner[slot] = op["node"]
            self.resolve_epoch_conflicts()
            return None
        if kind == "CLAIM":
            self.claim(op["node"], op["config_epoch"], op["slots"])
            self.resolve_epoch_conflicts()
            return None
        raise RouteError(f"unsupported op: {kind}")

    def snapshot(self):
        owned = {}
        for slot, node in self.owner.items():
            owned.setdefault(node, []).append(slot)
        return {
            "current_epoch": max(self.epochs.values()),
            "nodes": [
                {
                    "id": node_id,
                    "config_epoch": self.epochs[node_id],
                    "slots": compact(owned.get(node_id, [])),
                }
                for node_id in sorted(self.epochs)
            ],
            "migrations": [
                {"slot": slot, "from": source, "to": destination}
                for slot, (source, destination) in sorted(self.migrating.items())
            ],
        }


def evaluate_case(payload):
    if not isinstance(payload, dict):
        raise RouteError("case document must be a JSON object")
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        raise RouteError("name must be a non-empty string")
    nodes = _validate_nodes(payload.get("nodes"))
    node_ids = {node["id"] for node in nodes}
    _validate_ops(payload.get("ops"), node_ids)
    keys = payload.get("keys", [])
    if not isinstance(keys, list) or not all(isinstance(key, str) for key in keys):
        raise RouteError("optional keys must be a list of strings")

    cluster = Cluster(nodes, keys)
    replies = []
    for op in payload["ops"]:
        result = cluster.apply(op)
        if result is not None:
            replies.append(result)
    return {
        "name": name,
        "valid": True,
        "error": None,
        "replies": replies,
        **cluster.snapshot(),
    }

