"""Commit graph queries: ancestry checks, merge base and simple ranges."""

OPS = ("is_ancestor", "merge_base", "rev_list")


class GraphError(ValueError):
    """Input document does not follow the case schema."""


class Graph:
    def __init__(self, commits):
        if not isinstance(commits, list) or not commits:
            raise GraphError("commits must be a non-empty list")
        self.parents = {c["id"]: list(c.get("parents", [])) for c in commits}
        self.time = {c["id"]: c["time"] for c in commits}

    def ancestors(self, cid):
        out, stack = set(), [cid]
        while stack:
            cur = stack.pop()
            if cur not in out:
                out.add(cur)
                stack.extend(self.parents[cur])
        return out

    def order(self, ids):
        return sorted(ids, key=lambda c: (-self.time[c], c))

    def lookup(self, rev):
        if rev not in self.parents:
            raise GraphError(f"unknown revision {rev!r}")
        return rev

    def merge_base(self, query):
        commits = [self.lookup(r) for r in query.get("commits", [])]
        if len(commits) < 2:
            raise GraphError("merge_base needs two revisions")
        common = self.ancestors(commits[0]) & self.ancestors(commits[1])
        return self.order(common)[:1]

    def rev_list(self, query):
        spec = query.get("spec", "")
        if ".." in spec:
            left, right = spec.split("..", 1)
            picked = self.ancestors(self.lookup(right)) - self.ancestors(self.lookup(left))
        else:
            picked = self.ancestors(self.lookup(spec))
        return self.order(picked)

    def answer(self, query):
        op = query.get("op")
        if op == "is_ancestor":
            return self.lookup(query["a"]) in self.ancestors(self.lookup(query["b"]))
        if op == "merge_base":
            return self.merge_base(query)
        if op == "rev_list":
            return self.rev_list(query)
        raise GraphError(f"unsupported op {op!r}")


def evaluate_case(case):
    if not isinstance(case, dict) or not case.get("name") or not case.get("queries"):
        raise GraphError("case needs a non-empty name and queries")
    graph = Graph(case.get("commits"))
    results = [{"op": q.get("op"), "result": graph.answer(q)} for q in case["queries"]]
    return {"name": case["name"], "valid": True, "error": None, "results": results}
