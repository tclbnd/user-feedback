"""Replay collaborative edits on an RGA sequence with Peritext marks.

A delivery batch may contain duplicate operations or arrive in arbitrary
order.  Every replica therefore:

* buffers operations whose causal references have not arrived yet and drains
  the buffer as soon as the missing references are integrated (a redelivered
  operation is ignored);
* grows an RGA tree (Roh et al., 2010): siblings are ordered by the
  ``(clock, replica)`` rank in descending order, so concurrent inserts have a
  deterministic position that does not depend on delivery order;
* keeps deleted characters as tombstones, which keeps later inserts and mark
  ranges stable;
* derives rich text with Peritext-style range marks whose endpoints carry a
  ``before``/``after`` side.  Marks are evaluated against the final sequence,
  so their visible result is independent of arrival order as well.
"""

import re

ID_RE = re.compile(r"^([0-9]+)@([a-z0-9]{1,16})$")
REPLICA_RE = re.compile(r"^[a-z0-9]{1,16}$")
SIDES = ("before", "after")
# Fixed iteration order keeps span mark maps deterministic.
MARK_NAMES = ("bold", "italic", "link")


class CaseError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _schema(condition):
    if not condition:
        raise CaseError("BAD_SCHEMA")


def _is_endpoint(value):
    return (
        isinstance(value, dict)
        and isinstance(value.get("id"), str)
        and value.get("side") in SIDES
    )


def _is_scalar(char):
    return (
        isinstance(char, str)
        and len(char) == 1
        and not (0xD800 <= ord(char) <= 0xDFFF)
    )


def read_case(payload):
    """Validate one case and return indexed tables for replay."""
    _schema(isinstance(payload, dict))
    _schema(all(key in payload for key in ("name", "replicas", "ops", "deliveries")))
    name = payload["name"]
    replicas = payload["replicas"]
    ops = payload["ops"]
    deliveries = payload["deliveries"]

    _schema(isinstance(name, str) and bool(name))
    _schema(isinstance(replicas, list) and len(replicas) > 0)
    _schema(all(isinstance(r, str) and REPLICA_RE.fullmatch(r) for r in replicas))
    _schema(len(set(replicas)) == len(replicas))
    _schema(isinstance(ops, list))
    _schema(isinstance(deliveries, dict))
    replica_set = set(replicas)

    table = {}
    parsed = {}
    for op in ops:
        _schema(isinstance(op, dict))
        op_id = op.get("id")
        _schema(isinstance(op_id, str))
        match = ID_RE.fullmatch(op_id)
        if match is None:
            raise CaseError("BAD_ID")
        tick, owner = int(match.group(1)), match.group(2)
        if tick <= 0:
            raise CaseError("BAD_ID")
        if owner not in replica_set:
            raise CaseError("UNKNOWN_REPLICA")
        if op_id in table:
            raise CaseError("DUPLICATE_ID")

        kind = op.get("type")
        if kind == "insert":
            _schema(op["after"] is None or isinstance(op["after"], str))
            _schema(_is_scalar(op.get("char")))
        elif kind == "delete":
            _schema(isinstance(op.get("target"), str))
        elif kind == "mark":
            mark = op.get("mark")
            _schema(mark in MARK_NAMES)
            value = op.get("value")
            if mark == "link":
                _schema(value is None or (isinstance(value, str) and value != ""))
            else:
                _schema(value is None or isinstance(value, bool))
            _schema(op.get("start") is None or _is_endpoint(op["start"]))
            _schema(op.get("end") is None or _is_endpoint(op["end"]))
        else:
            raise CaseError("BAD_SCHEMA")

        table[op_id] = op
        parsed[op_id] = (tick, owner)

    def check_ref(ref_id, op_id):
        if ref_id not in table:
            raise CaseError("BAD_REF")
        tick, owner = parsed[op_id]
        ref_tick, ref_owner = parsed[ref_id]
        # An operation can only reference an earlier operation of its own
        # replica; a backwards clock breaks the causal order.
        if ref_owner == owner and ref_tick >= tick:
            raise CaseError("CLOCK_ORDER")

    for op_id, op in table.items():
        kind = op["type"]
        if kind == "insert":
            parent = op["after"]
            if parent is not None:
                check_ref(parent, op_id)
                if table[parent]["type"] != "insert":
                    raise CaseError("BAD_REF")
        elif kind == "delete":
            target = op["target"]
            check_ref(target, op_id)
            if table[target]["type"] != "insert":
                raise CaseError("BAD_REF")
        else:
            for endpoint in (op["start"], op["end"]):
                if endpoint is not None:
                    check_ref(endpoint["id"], op_id)

    for replica, keys in deliveries.items():
        if replica not in replica_set:
            raise CaseError("UNKNOWN_REPLICA")
        _schema(isinstance(keys, list))
        for key in keys:
            _schema(isinstance(key, str))
            if key not in table:
                raise CaseError("UNKNOWN_OP")

    return name, replicas, table, deliveries, parsed


class Replay:
    """State machine that integrates one replica's delivery stream."""

    def __init__(self, table, parsed):
        self.table = table
        self.parsed = parsed
        # id -> node dict; the None key holds the virtual root.
        self.nodes = {None: {"children": []}}
        self.applied = set()
        self.clock = 0

    def rank(self, op_id):
        # Larger rank sorts first: higher clock, then lexicographic replica.
        return self.parsed[op_id]

    def _ready(self, op):
        kind = op["type"]
        if kind == "insert":
            parent = op["after"]
            return parent is None or parent in self.applied
        if kind == "delete":
            return op["target"] in self.applied
        for endpoint in (op["start"], op["end"]):
            if endpoint is not None and endpoint["id"] not in self.applied:
                return False
        return True

    def _integrate(self, op):
        op_id = op["id"]
        kind = op["type"]
        if kind == "insert":
            parent = op["after"]
            if parent is None:
                siblings = self.nodes[None]["children"]
            else:
                siblings = self.nodes[parent]["children"]
            mine = self.rank(op_id)
            pos = 0
            while pos < len(siblings) and self.rank(siblings[pos]) > mine:
                pos += 1
            siblings.insert(pos, op_id)
            self.nodes[op_id] = {
                "parent": parent,
                "children": [],
                "char": op["char"],
                "deleted": False,
            }
        elif kind == "delete":
            target = op["target"]
            if target in self.nodes:
                # Idempotent tombstone: repeated delete deliveries stay safe.
                self.nodes[target]["deleted"] = True
        # Marks carry no mutable state; they are resolved after replay.

    def run(self, keys):
        """Deliver operation ids, skipping redeliveries; return pending ops."""
        delivered = set()
        queue = []
        for key in keys:
            if key in delivered:
                continue
            delivered.add(key)
            tick = self.parsed[key][0]
            if tick > self.clock:
                self.clock = tick
            queue.append(self.table[key])

        while queue:
            remaining = []
            progressed = False
            for op in queue:
                if self._ready(op):
                    self._integrate(op)
                    self.applied.add(op["id"])
                    progressed = True
                else:
                    remaining.append(op)
            queue = remaining
            if not progressed:
                break
        return queue

    def linearize(self):
        """Pre-order walk of the RGA tree, tombstones included."""
        order = []
        stack = list(reversed(self.nodes[None]["children"]))
        while stack:
            op_id = stack.pop()
            order.append(op_id)
            for child in reversed(self.nodes[op_id]["children"]):
                stack.append(child)
        return order

    @staticmethod
    def _boundary(endpoint, default, index):
        if endpoint is None:
            return default
        return index[endpoint["id"]] + (1 if endpoint["side"] == "after" else 0)

    def render(self, sequence):
        """Resolve Peritext marks on the final sequence and build spans."""
        size = len(sequence)
        index = {op_id: i for i, op_id in enumerate(sequence)}
        # Per-character winner for each mark: (rank, value).
        winners = [{} for _ in range(size)]

        for op_id in self.applied:
            op = self.table[op_id]
            if op["type"] != "mark":
                continue
            lo = self._boundary(op["start"], 0, index)
            hi = self._boundary(op["end"], size, index)
            if lo >= hi:
                continue
            mark = op["mark"]
            rank = self.rank(op_id)
            for pos in range(lo, hi):
                current = winners[pos].get(mark)
                if current is None or rank > current[0]:
                    winners[pos][mark] = (rank, op["value"])

        text_parts = []
        spans = []
        for pos, op_id in enumerate(sequence):
            node = self.nodes[op_id]
            if node["deleted"]:
                continue
            marks = {}
            for mark in MARK_NAMES:
                entry = winners[pos].get(mark)
                if entry is not None and entry[1] is not None:
                    marks[mark] = entry[1]
            text_parts.append(node["char"])
            if spans and spans[-1]["marks"] == marks:
                spans[-1]["text"] += node["char"]
            else:
                spans.append({"text": node["char"], "marks": marks})
        return "".join(text_parts), spans


def evaluate_case(payload):
    name, replicas, table, deliveries, parsed = read_case(payload)
    states = []
    for replica in replicas:
        replay = Replay(table, parsed)
        pending = replay.run(deliveries.get(replica, []))
        sequence = replay.linearize()
        text, spans = replay.render(sequence)
        states.append({
            "replica": replica,
            "text": text,
            "spans": spans,
            "clock": replay.clock,
            "pending": len(pending),
        })

    baseline = (states[0]["text"], states[0]["spans"])
    converged = all((state["text"], state["spans"]) == baseline for state in states)
    return {
        "name": name,
        "valid": True,
        "error": None,
        "converged": converged,
        "replicas": states,
    }
