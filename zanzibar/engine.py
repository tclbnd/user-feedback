"""Baseline ReBAC checker supporting simple direct tuples and union rewrites."""


class ZanzibarEngine:
    def __init__(self, namespaces, tuples=None, max_depth=16):
        self.namespaces = namespaces
        self.max_depth = max_depth
        self.tuples = set()
        for t in tuples or []:
            self.tuples.add((t["object"], t["relation"], t["subject"]))

    def write(self, t):
        key = (t["object"], t["relation"], t["subject"])
        added = key not in self.tuples
        self.tuples.add(key)
        return {"op": "write", "added": added, "tuple_count": len(self.tuples)}

    def delete(self, t):
        key = (t["object"], t["relation"], t["subject"])
        removed = key in self.tuples
        self.tuples.discard(key)
        return {"op": "delete", "removed": removed, "tuple_count": len(self.tuples)}

    def _eval_node(self, obj, rel, subject, node, visited):
        op = node["op"]
        if op == "this":
            for o, r, s in self.tuples:
                if o == obj and r == rel:
                    if s == subject:
                        return True
                    if "#" in s:
                        uo, ur = s.split("#", 1)
                        if self._check_rel(uo, ur, subject, visited):
                            return True
            return False
        if op == "computed_userset":
            return self._check_rel(obj, node["relation"], subject, visited)
        if op == "union":
            return any(self._eval_node(obj, rel, subject, c, visited) for c in node["children"])
        return False

    def _check_rel(self, obj, rel, subject, visited):
        if (obj, rel) in visited:
            return False
        visited.add((obj, rel))
        otype = obj.split(":", 1)[0]
        ns = self.namespaces.get(otype)
        if not ns or rel not in ns:
            return False
        return self._eval_node(obj, rel, subject, ns[rel], visited)

    def check(self, obj, rel, subject):
        allowed = self._check_rel(obj, rel, subject, set())
        return {"op": "check", "allowed": allowed, "diagnostics": []}

    def list_objects(self, object_type, relation, subject):
        out = sorted({o for o, r, s in self.tuples if o.startswith(object_type + ":") and r == relation and s == subject})
        return {"op": "list_objects", "objects": out}


def run_scenario(namespaces, tuples, max_depth, operations):
    eng = ZanzibarEngine(namespaces, tuples=tuples, max_depth=max_depth)
    out = []
    for item in operations:
        op = item["op"]
        if op == "write":
            out.append(eng.write(item["tuple"]))
        elif op == "delete":
            out.append(eng.delete(item["tuple"]))
        elif op == "check":
            out.append(eng.check(item["object"], item["relation"], item["subject"]))
        elif op == "list_objects":
            out.append(eng.list_objects(item["object_type"], item["relation"], item["subject"]))
    return out
