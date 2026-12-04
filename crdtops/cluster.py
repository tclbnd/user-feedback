"""Baseline replicated state cluster with simple counter and set merge."""


class CRDTCluster:
    def __init__(self, crdt_type, replicas, lww_bias="add"):
        self.crdt_type = crdt_type
        self.lww_bias = lww_bias
        self.states = {}
        for r in replicas:
            if crdt_type == "pn_counter":
                self.states[r] = {"val": 0}
            else:
                self.states[r] = {"items": set()}

    def _val(self, r):
        if self.crdt_type == "pn_counter":
            return self.states[r]["val"]
        return sorted(self.states[r]["items"])

    def apply(self, item):
        op = item["op"]
        if op in ("inc", "dec"):
            r = item["replica"]
            if r not in self.states:
                return {"op": op, "ok": False, "error_code": "UNKNOWN_REPLICA", "replica": r, "value": None}
            if self.crdt_type != "pn_counter":
                return {"op": op, "ok": False, "error_code": "UNSUPPORTED_OP", "replica": r, "value": None}
            self.states[r]["val"] += item["delta"] if op == "inc" else -item["delta"]
            return {"op": op, "ok": True, "error_code": None, "replica": r, "value": self._val(r)}
        if op in ("add", "remove"):
            r = item["replica"]
            if r not in self.states:
                return {"op": op, "ok": False, "error_code": "UNKNOWN_REPLICA", "replica": r, "value": None}
            if self.crdt_type == "pn_counter":
                return {"op": op, "ok": False, "error_code": "UNSUPPORTED_OP", "replica": r, "value": None}
            if op == "add":
                self.states[r]["items"].add(item["element"])
            else:
                self.states[r]["items"].discard(item["element"])
            return {"op": op, "ok": True, "error_code": None, "replica": r, "value": self._val(r)}
        if op == "merge":
            src, dst = item["src"], item["dst"]
            if src not in self.states or dst not in self.states:
                return {"op": "merge", "ok": False, "error_code": "UNKNOWN_REPLICA", "replica": dst, "value": None}
            if self.crdt_type == "pn_counter":
                self.states[dst]["val"] += self.states[src]["val"]
            else:
                self.states[dst]["items"] |= self.states[src]["items"]
            return {"op": "merge", "ok": True, "error_code": None, "replica": dst, "value": self._val(dst)}
        if op == "query":
            r = item["replica"]
            if r not in self.states:
                return {"op": "query", "ok": False, "error_code": "UNKNOWN_REPLICA", "replica": r, "value": None}
            return {"op": "query", "ok": True, "error_code": None, "replica": r, "value": self._val(r)}
        return {"op": "verify_laws", "ok": False, "error_code": "NOT_IMPLEMENTED", "idempotent": None, "commutative": None, "associative": None, "merged_value": None}


def run_scenario(crdt_type, replicas, lww_bias, operations):
    cl = CRDTCluster(crdt_type, replicas, lww_bias=lww_bias)
    return [cl.apply(op) for op in operations]
