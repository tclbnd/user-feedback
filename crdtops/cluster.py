"""State-based CvRDT multi-replica merge engines.

Implements three conflict-free replicated data types following the
state-based CvRDT specification (Shapiro et al. 2011):

* PN-Counter        -- per-replica positive/negative grow-only vectors
                       merged with a component-wise maximum, which makes
                       re-delivered merges idempotent.
* LWW-Element-Set   -- per-element add/remove tombstones keyed by the
                       composite ``(ts, replica_id)`` timestamp, with an
                       explicit add/remove bias used to arbitrate an exact
                       tie (the replica id is the first tie breaker).
* OR-Set            -- Add-Wins / Observed-Remove set whose every add
                       carries a unique causal tag ``"replica:seq"``; a
                       remove only tombstones the tags observed locally,
                       so concurrent adds on other replicas survive.

Every merge is a join under a partial order, therefore the operations are
idempotent, commutative and associative; ``verify_laws`` checks those laws
on deep copies so that real replica state is never mutated.
"""

import copy

# ---------------------------------------------------------------------------
# State construction, joins and queries
# ---------------------------------------------------------------------------


def _fresh_state(crdt_type):
    """Return the bottom (identity) state for ``crdt_type``."""
    if crdt_type == "pn_counter":
        return {"p": {}, "n": {}}
    if crdt_type == "lww_set":
        return {"add_set": {}, "rem_set": {}}
    if crdt_type == "or_set":
        return {"seq": 0, "elements": {}, "tombstones": set()}
    raise ValueError(f"unknown crdt_type: {crdt_type!r}")


def _join_pn(dst, src):
    """Component-wise maximum join of the P/N vectors."""
    for replica, value in src["p"].items():
        if value > dst["p"].get(replica, 0):
            dst["p"][replica] = value
    for replica, value in src["n"].items():
        if value > dst["n"].get(replica, 0):
            dst["n"][replica] = value
    return dst


def _join_lww(dst, src):
    """Per-element maximum composite-key join of add/remove tombstone maps."""
    for elem, key in src["add_set"].items():
        if elem not in dst["add_set"] or key > dst["add_set"][elem]:
            dst["add_set"][elem] = key
    for elem, key in src["rem_set"].items():
        if elem not in dst["rem_set"] or key > dst["rem_set"][elem]:
            dst["rem_set"][elem] = key
    return dst


def _join_or(dst, src):
    """Join of an OR-Set: union tombstones, then subtract them from tags."""
    dst["tombstones"] = dst["tombstones"] | src["tombstones"]
    # The monotonic per-replica sequence counter is merged by maximum so
    # that freshly generated causal tags stay globally unique.
    dst["seq"] = max(dst["seq"], src["seq"])
    for elem, tags in src["elements"].items():
        merged = dst["elements"].get(elem, set()) | tags
        dst["elements"][elem] = merged - dst["tombstones"]
        if not dst["elements"][elem]:
            del dst["elements"][elem]
    for elem in list(dst["elements"]):
        dst["elements"][elem] -= dst["tombstones"]
        if not dst["elements"][elem]:
            del dst["elements"][elem]
    return dst


def join_states(crdt_type, dst, src, lww_bias="add"):
    """Return ``dst`` joined with ``src`` (a least-upper-bound merge).

    ``src`` is never mutated. The bias argument only matters for the LWW
    query semantics and is accepted here for a uniform call signature.
    """
    if crdt_type == "pn_counter":
        return _join_pn(dst, src)
    if crdt_type == "lww_set":
        return _join_lww(dst, src)
    if crdt_type == "or_set":
        return _join_or(dst, src)
    raise ValueError(f"unknown crdt_type: {crdt_type!r}")


def _query_pn(state):
    return sum(state["p"].values()) - sum(state["n"].values())


def _query_lww(state, lww_bias):
    visible = []
    for elem, add_key in state["add_set"].items():
        rem_key = state["rem_set"].get(elem)
        if rem_key is None:
            visible.append(elem)
        elif add_key > rem_key:
            visible.append(elem)
        elif add_key == rem_key and lww_bias == "add":
            visible.append(elem)
    return sorted(visible)


def _query_or(state):
    return sorted(state["elements"])


def query_state(crdt_type, state, lww_bias="add"):
    """Return the external value represented by an internal state."""
    if crdt_type == "pn_counter":
        return _query_pn(state)
    if crdt_type == "lww_set":
        return _query_lww(state, lww_bias)
    if crdt_type == "or_set":
        return _query_or(state)
    raise ValueError(f"unknown crdt_type: {crdt_type!r}")


# ---------------------------------------------------------------------------
# Replica cluster
# ---------------------------------------------------------------------------


class CRDTCluster:
    def __init__(self, crdt_type, replicas, lww_bias="add"):
        self.crdt_type = crdt_type
        self.lww_bias = lww_bias
        self.states = {r: _fresh_state(crdt_type) for r in replicas}

    # -- helpers -----------------------------------------------------------

    def _value(self, replica):
        return query_state(self.crdt_type, self.states[replica], self.lww_bias)

    def _error(self, op, replica, code):
        if op == "verify_laws":
            return {
                "op": "verify_laws",
                "ok": False,
                "error_code": code,
                "idempotent": None,
                "commutative": None,
                "associative": None,
                "merged_value": None,
            }
        return {"op": op, "ok": False, "error_code": code, "replica": replica, "value": None}

    # -- operations --------------------------------------------------------

    def _apply_counter(self, item, op, replica):
        if self.crdt_type != "pn_counter":
            return self._error(op, replica, "UNSUPPORTED_OP")
        delta = item["delta"]
        component = "p" if op == "inc" else "n"
        state = self.states[replica]
        state[component][replica] = state[component].get(replica, 0) + delta
        return {"op": op, "ok": True, "error_code": None, "replica": replica, "value": self._value(replica)}

    def _apply_lww(self, item, op, replica):
        if self.crdt_type != "lww_set":
            return self._error(op, replica, "UNSUPPORTED_OP")
        ts = item.get("ts")
        if not isinstance(ts, int) or isinstance(ts, bool) or ts < 0:
            return self._error(op, replica, "INVALID_OP")
        element = item["element"]
        key = (ts, replica)
        state = self.states[replica]
        target = state["add_set"] if op == "add" else state["rem_set"]
        # Full tombstones are retained: only the maximal composite key wins.
        if element not in target or key > target[element]:
            target[element] = key
        return {"op": op, "ok": True, "error_code": None, "replica": replica, "value": self._value(replica)}

    def _apply_or(self, item, op, replica):
        if self.crdt_type != "or_set":
            return self._error(op, replica, "UNSUPPORTED_OP")
        element = item["element"]
        state = self.states[replica]
        if op == "add":
            state["seq"] += 1
            tag = f"{replica}:{state['seq']}"
            state["elements"].setdefault(element, set()).add(tag)
        else:
            # Observed-remove: only tags currently visible on this replica
            # are moved into tombstones; unseen concurrent tags are safe.
            observed = state["elements"].pop(element, set())
            state["tombstones"] |= observed
        return {"op": op, "ok": True, "error_code": None, "replica": replica, "value": self._value(replica)}

    def _apply_merge(self, item):
        src, dst = item["src"], item["dst"]
        if src not in self.states or dst not in self.states:
            return self._error("merge", dst, "UNKNOWN_REPLICA")
        if src != dst:
            join_states(self.crdt_type, self.states[dst], self.states[src], self.lww_bias)
        return {"op": "merge", "ok": True, "error_code": None, "replica": dst, "value": self._value(dst)}

    def _apply_verify_laws(self, item):
        replica_ids = item["replicas"]
        if any(r not in self.states for r in replica_ids):
            return self._error("verify_laws", None, "UNKNOWN_REPLICA")

        def _same_state(left, right):
            # A law holds only when both the full internal state and the
            # externally observable query value are indistinguishable.
            if left != right:
                return False
            left_value = query_state(self.crdt_type, left, self.lww_bias)
            right_value = query_state(self.crdt_type, right, self.lww_bias)
            return left_value == right_value

        # Every check runs on deep copies so the live replicas are untouched.
        snapshots = [copy.deepcopy(self.states[r]) for r in replica_ids]
        a = snapshots[0]
        b = snapshots[1]

        idempotent = _same_state(
            join_states(self.crdt_type, copy.deepcopy(a), a, self.lww_bias), a)

        ab = join_states(self.crdt_type, copy.deepcopy(a), b, self.lww_bias)
        ba = join_states(self.crdt_type, copy.deepcopy(b), a, self.lww_bias)
        commutative = _same_state(ab, ba)

        associative = None
        merged = ab
        if len(snapshots) == 3:
            c = snapshots[2]
            left = join_states(self.crdt_type, copy.deepcopy(ab), c, self.lww_bias)
            right = join_states(self.crdt_type,
                                join_states(self.crdt_type, copy.deepcopy(b), c, self.lww_bias),
                                copy.deepcopy(a), self.lww_bias)
            associative = _same_state(left, right)
            merged = left

        ok = idempotent and commutative and (associative is None or associative)
        return {
            "op": "verify_laws",
            "ok": ok,
            "error_code": None,
            "idempotent": idempotent,
            "commutative": commutative,
            "associative": associative,
            "merged_value": query_state(self.crdt_type, merged, self.lww_bias),
        }

    def apply(self, item):
        op = item["op"]

        if op in ("inc", "dec"):
            replica = item["replica"]
            if replica not in self.states:
                return self._error(op, replica, "UNKNOWN_REPLICA")
            return self._apply_counter(item, op, replica)

        if op in ("add", "remove"):
            replica = item["replica"]
            if replica not in self.states:
                return self._error(op, replica, "UNKNOWN_REPLICA")
            if self.crdt_type == "pn_counter":
                return self._error(op, replica, "UNSUPPORTED_OP")
            if self.crdt_type == "lww_set":
                return self._apply_lww(item, op, replica)
            return self._apply_or(item, op, replica)

        if op == "merge":
            return self._apply_merge(item)

        if op == "query":
            replica = item["replica"]
            if replica not in self.states:
                return self._error("query", replica, "UNKNOWN_REPLICA")
            return {"op": "query", "ok": True, "error_code": None,
                    "replica": replica, "value": self._value(replica)}

        if op == "verify_laws":
            return self._apply_verify_laws(item)

        return self._error(op, item.get("replica"), "UNSUPPORTED_OP")


def run_scenario(crdt_type, replicas, lww_bias, operations):
    cluster = CRDTCluster(crdt_type, replicas, lww_bias=lww_bias)
    return [cluster.apply(op) for op in operations]
