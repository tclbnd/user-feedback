"""Baseline flat single-layer neighbor graph prototype."""

import math


def _dist(a, b, metric):
    if metric == "l2":
        return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 1.0
    return 1.0 - sum(x * y for x, y in zip(a, b)) / (na * nb)


class HNSWIndex:
    def __init__(self, dim, metric, m, ef_construction, select_mode="heuristic", keep_pruned=True):
        self.dim = dim
        self.metric = metric
        self.m = m
        self.ef_construction = ef_construction
        self.vectors = {}
        self.deleted = set()
        self.layers = {0: {}}
        self.entry_point = None
        self.max_level = -1

    def insert(self, node_id, vector, level):
        if len(vector) != self.dim:
            return {"op": "insert", "ok": False, "error_code": "DIM_MISMATCH", "node_id": node_id, "level": None, "entry_point": self.entry_point, "max_level": self.max_level}
        if node_id in self.vectors:
            return {"op": "insert", "ok": False, "error_code": "NODE_EXISTS", "node_id": node_id, "level": None, "entry_point": self.entry_point, "max_level": self.max_level}
        vec = [float(x) for x in vector]
        self.vectors[node_id] = vec
        self.layers[0][node_id] = []
        if self.entry_point is None:
            self.entry_point = node_id
            self.max_level = level
        else:
            cands = sorted(
                ((_dist(vec, v, self.metric), nid) for nid, v in self.vectors.items() if nid != node_id),
                key=lambda x: (round(x[0], 12), x[1]),
            )[: self.m]
            for _, nid in cands:
                self.layers[0][node_id].append(nid)
                self.layers[0][nid].append(node_id)
                self.layers[0][nid] = sorted(set(self.layers[0][nid]))[: self.m]
            self.layers[0][node_id] = sorted(set(self.layers[0][node_id]))
            if level > self.max_level:
                self.entry_point = node_id
                self.max_level = level
        return {"op": "insert", "ok": True, "error_code": None, "node_id": node_id, "level": level, "entry_point": self.entry_point, "max_level": self.max_level}

    def delete(self, node_id):
        if node_id not in self.vectors or node_id in self.deleted:
            return {"op": "delete", "ok": True, "error_code": None, "node_id": node_id, "deleted": False}
        self.deleted.add(node_id)
        for nb in list(self.layers[0].get(node_id, [])):
            if node_id in self.layers[0].get(nb, []):
                self.layers[0][nb].remove(node_id)
        self.layers[0][node_id] = []
        return {"op": "delete", "ok": True, "error_code": None, "node_id": node_id, "deleted": True}

    def search(self, query, k, ef_search):
        if len(query) != self.dim:
            return {"op": "search", "ok": False, "error_code": "DIM_MISMATCH", "hits": None}
        q = [float(x) for x in query]
        scored = sorted(
            ((_dist(q, v, self.metric), nid) for nid, v in self.vectors.items() if nid not in self.deleted),
            key=lambda x: (round(x[0], 12), x[1]),
        )[:k]
        return {"op": "search", "ok": True, "error_code": None, "hits": [{"node_id": nid, "distance": round(d, 6)} for d, nid in scored]}

    def inspect(self):
        return {
            "op": "inspect",
            "ok": True,
            "error_code": None,
            "entry_point": self.entry_point,
            "max_level": self.max_level,
            "active_count": len(self.vectors) - len(self.deleted),
            "deleted_count": len(self.deleted),
            "layers": {str(l): {nid: sorted(nbs) for nid, nbs in sorted(adj.items())} for l, adj in sorted(self.layers.items())},
        }


def run_scenario(dim, metric, m, ef_construction, select_mode, keep_pruned, operations):
    idx = HNSWIndex(dim, metric, m, ef_construction, select_mode=select_mode, keep_pruned=keep_pruned)
    out = []
    for item in operations:
        op = item["op"]
        if op == "insert":
            out.append(idx.insert(item["node_id"], item["vector"], item["level"]))
        elif op == "delete":
            out.append(idx.delete(item["node_id"]))
        elif op == "search":
            out.append(idx.search(item["query"], item["k"], item["ef_search"]))
        elif op == "inspect":
            out.append(idx.inspect())
    return out
