"""物品协同过滤召回审计：Swing 与 Adjusted Cosine 相似度、近邻与召回。"""

import math


class CFError(ValueError):
    """携带错误码的输入错误。"""


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _int(value, low, high=None):
    return type(value) is int and value >= low and (high is None or value <= high)


def _interactions(raw, n_users, n_items):
    if not isinstance(raw, list):
        raise CFError("BAD_INTERACTIONS")
    out = {}
    for entry in raw:
        if not isinstance(entry, list) or len(entry) != 3:
            raise CFError("BAD_INTERACTIONS")
        u, i, r = entry
        if not _int(u, 0, n_users - 1) or not _int(i, 0, n_items - 1) or not _finite(r):
            raise CFError("BAD_INTERACTIONS")
        out[(u, i)] = float(r)
    return out


def _params(raw, method):
    if method not in ("swing", "adjusted_cosine"):
        raise CFError("BAD_METHOD")
    if not isinstance(raw, dict):
        raise CFError("BAD_PARAMS")
    alpha, penalty = raw.get("alpha", 1.0), raw.get("penalty", "none")
    k, common = raw.get("neighbors"), raw.get("min_common", 1)
    if not _finite(alpha) or alpha < 0 or penalty not in ("none", "iuf") or not _int(k, 1) or not _int(common, 1):
        raise CFError("BAD_PARAMS")
    return {"neighbors": k, "min_common": common}


class Graph:
    def __init__(self, ratings, method, params):
        self.method, self.p, self.rating = method, params, ratings
        self.items_of, self.users_of = {}, {}
        for (u, i) in ratings:
            self.items_of.setdefault(u, []).append(i)
            self.users_of.setdefault(i, []).append(u)

    def swing(self, users):
        total = 0.0
        for u in users:
            for v in users:
                if u != v:
                    total += 1.0 / (1.0 + len(set(self.items_of[u]) & set(self.items_of[v])))
        return total

    def _centered(self, i):
        raters = self.users_of.get(i, [])
        mean = sum(self.rating[(u, i)] for u in raters) / len(raters)
        return {u: self.rating[(u, i)] - mean for u in raters}

    def adjusted_cosine(self, i, j, users):
        di, dj = self._centered(i), self._centered(j)
        num = sum(di[u] * dj[u] for u in users)
        ni = sum(v * v for v in di.values())
        nj = sum(v * v for v in dj.values())
        if ni == 0 or nj == 0:
            return 0.0
        return num / math.sqrt(ni * nj)

    def similarity(self, i, j):
        users = [u for u in self.users_of.get(i, []) if u in self.users_of.get(j, [])]
        if len(users) < self.p["min_common"]:
            return None
        if self.method == "swing":
            return self.swing(users)
        return self.adjusted_cosine(i, j, users)

    def neighbors(self, i):
        cand = []
        for u in self.users_of.get(i, []):
            for j in self.items_of[u]:
                if j != i and j not in cand:
                    cand.append(j)
        scored = [(j, self.similarity(i, j)) for j in cand]
        kept = [(j, s) for j, s in scored if s is not None]
        kept.sort(key=lambda js: -js[1])
        return kept[:self.p["neighbors"]]


def _query(doc, n_users, n_items):
    targets, rec = doc.get("targets", []), doc.get("recommend")
    if not isinstance(targets, list) or not all(_int(t, 0, n_items - 1) for t in targets):
        raise CFError("BAD_QUERY")
    if rec is not None and (not isinstance(rec, dict) or not _int(rec.get("topk"), 1)):
        raise CFError("BAD_QUERY")
    return targets, rec


def evaluate(doc):
    if not isinstance(doc, dict):
        raise CFError("BAD_FIXTURE")
    n_users, n_items = doc.get("n_users"), doc.get("n_items")
    if not _int(n_users, 1) or not _int(n_items, 1):
        raise CFError("BAD_INTERACTIONS")
    ratings = _interactions(doc.get("interactions"), n_users, n_items)
    method = doc.get("method")
    params = _params(doc.get("params"), method)
    targets, rec = _query(doc, n_users, n_items)

    graph = Graph(ratings, method, params)
    pairs = sum(1 for i in range(n_items) for j in range(i + 1, n_items) if graph.similarity(i, j) is not None)
    neighbors = []
    for t in targets:
        found = graph.neighbors(t)
        neighbors.append({"item": t, "ids": [j for j, _ in found], "scores": [s for _, s in found]})

    recs = []
    for u in (rec or {}).get("users", []):
        seen = graph.items_of.get(u, [])
        totals = {}
        for j in range(n_items):
            if j not in seen:
                sims = [graph.similarity(i, j) for i in seen]
                totals[j] = sum(s for s in sims if s is not None)
        order = sorted((j for j in totals if totals[j] > 0), key=lambda j: -totals[j])[:rec["topk"]]
        recs.append({"user": u, "ids": order, "scores": [totals[j] for j in order]})
    return {"method": method, "n_users": n_users, "n_items": n_items, "pairs": pairs,
            "neighbors": neighbors, "recommendations": recs}
