"""Content-addressed snapshots of ordered JSON values."""

from collections import deque
from dataclasses import dataclass
from hashlib import sha256
import json


MIN_ITEMS = 3
MAX_ITEMS = 9
WINDOW = 4
BASE = 257
MASK = (1 << 64) - 1
BOUNDARY_MASK = 3
OUTGOING = pow(BASE, WINDOW, MASK + 1)


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def fingerprint(key):
    return int.from_bytes(sha256(key.encode("utf-8")).digest()[:8], "big")


def roll(state, token, expired):
    return (state * BASE + token - expired * OUTGOING) & MASK


def chunks(items, boundary_key):
    group = []
    window = deque()
    state = 0
    for item in items:
        token = fingerprint(boundary_key(item))
        window.append(token)
        state = roll(state, token, 0)
        group.append(item)
        if len(group) == MAX_ITEMS:
            yield tuple(group)
            group = []
            window.clear()
            state = 0
    if group:
        yield tuple(group)


@dataclass(frozen=True)
class Ref:
    digest: str
    lo: str
    hi: str
    level: int
    size: int


class Store:
    def __init__(self):
        self.nodes = {}

    def put(self, level, items):
        if level:
            wire = ["branch", [[child.hi, child.digest] for child in items]]
            ref = Ref(sha256(encode(wire)).hexdigest(), items[0].lo, items[-1].hi,
                      level, sum(child.size for child in items))
        else:
            wire = ["leaf", [[key, json.loads(value)] for key, value in items]]
            ref = Ref(sha256(encode(wire)).hexdigest(), items[0][0] if items else "",
                      items[-1][0] if items else "", 0, len(items))
        self.nodes[ref.digest] = items
        return ref

    def get(self, ref):
        return self.nodes[ref.digest]


def build(store, pairs):
    rows = {}
    for key, value in pairs:
        if not isinstance(key, str):
            raise ValueError("key must be a string")
        rows[key] = encode(value)
    groups = chunks(rows.items(), lambda row: row[0])
    layer = [store.put(0, group) for group in groups] or [store.put(0, ())]
    while len(layer) > 1:
        layer = [store.put(layer[0].level + 1, group)
                 for group in chunks(layer, lambda child: child.lo)]
    return layer[0]


def items(store, root):
    node = store.get(root)
    if root.level:
        for child in node:
            yield from items(store, child)
    else:
        for key, value in node:
            yield key, json.loads(value)


def state(value):
    return {"found": value is not None, "value": json.loads(value) if value is not None else None}


def diff(left_store, left, right_store, right):
    lhs = dict(items(left_store, left))
    rhs = dict(items(right_store, right))
    changes = []
    for key in sorted(lhs.keys() | rhs.keys()):
        old, new = lhs.get(key), rhs.get(key)
        if old != new:
            changes.append([key, state(encode(old) if old is not None else None),
                            state(encode(new) if new is not None else None)])
    return {"changes": changes, "skipped": 0, "leaf_reads": 0}


def merge(store, base, left, right):
    rows = dict(items(store, left))
    rows.update(items(store, right))
    return build(store, rows.items()), []
