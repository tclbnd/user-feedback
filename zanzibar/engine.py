"""Google Zanzibar style ReBAC relation-graph permission checker.

Supports Userset Rewrite expressions (``this`` / ``computed_userset`` /
``tuple_to_userset`` / ``union`` / ``intersection`` / ``exclusion``),
same-type wildcard subjects (``type:*``) and path-based cycle / depth
diagnostics.
"""

CYCLE_DETECTED = "CYCLE_DETECTED"
MAX_DEPTH_EXCEEDED = "MAX_DEPTH_EXCEEDED"
UNKNOWN_NAMESPACE = "UNKNOWN_NAMESPACE"
UNKNOWN_RELATION = "UNKNOWN_RELATION"


def _split_ref(ref):
    """Split a ``type:id`` reference into ``(type, id)``."""
    return ref.partition(":")[0::2]


class ZanzibarEngine:
    def __init__(self, namespaces, tuples=None, max_depth=16):
        self.namespaces = namespaces
        self.max_depth = max_depth
        self.tuples = set()
        for t in tuples or []:
            self.tuples.add((t["object"], t["relation"], t["subject"]))
        # Diagnostics collected during the current top-level ``check``.
        self._diagnostics = set()

    # -- tuple storage -------------------------------------------------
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

    # -- rewrite evaluation -------------------------------------------
    def _eval_node(self, obj, rel, subject, node, path, depth):
        op = node.get("op")
        if op == "this":
            return self._eval_this(obj, rel, subject, path, depth)
        if op == "computed_userset":
            return self._check_rel(obj, node["relation"], subject, path, depth + 1)
        if op == "tuple_to_userset":
            return self._eval_tuple_to_userset(node, obj, subject, path, depth)
        if op == "union":
            for child in node.get("children") or []:
                if self._eval_node(obj, rel, subject, child, path, depth):
                    return True
            return False
        if op == "intersection":
            children = node.get("children") or []
            if not children:
                return False
            for child in children:
                if not self._eval_node(obj, rel, subject, child, path, depth):
                    return False
            return True
        if op == "exclusion":
            if not self._eval_node(obj, rel, subject, node["base"], path, depth):
                return False
            return not self._eval_node(obj, rel, subject, node["subtract"], path, depth)
        return False

    def _eval_this(self, obj, rel, subject, path, depth):
        """Evaluate the direct tuples of ``(obj, rel)`` against ``subject``.

        A tuple matches when its subject exactly equals the query subject, is
        a same-type wildcard ``s_type:*``, or is an indirect userset
        ``u_obj#u_rel`` whose own check succeeds.
        """
        q_type, _ = _split_ref(subject)
        for o, r, s in sorted(self.tuples):
            if o != obj or r != rel:
                continue
            if s == subject:
                return True
            if "#" in s:
                u_obj, u_rel = s.split("#", 1)
                if self._check_rel(u_obj, u_rel, subject, path, depth + 1):
                    return True
                continue
            s_type, s_id = _split_ref(s)
            if s_id == "*" and s_type == q_type:
                return True
        return False

    def _eval_tuple_to_userset(self, node, obj, subject, path, depth):
        """Walk ``(obj, tupleset)`` tuples and evaluate ``computed_userset``.

        Only plain object references (no ``#``, not a wildcard) are followed.
        Targets whose type or ``computed_userset`` relation is undefined are
        silently skipped.
        """
        tupleset = node["tupleset"]
        computed = node["computed_userset"]
        for o, r, s in sorted(self.tuples):
            if o != obj or r != tupleset:
                continue
            if "#" in s:
                continue
            t_type, t_id = _split_ref(s)
            if not t_id or t_id == "*":
                continue
            target_ns = self.namespaces.get(t_type)
            if target_ns is None or computed not in target_ns:
                continue
            if self._check_rel(s, computed, subject, path, depth + 1):
                return True
        return False

    def _check_rel(self, obj, rel, subject, path, depth):
        """Check ``(obj, rel)`` for ``subject``.

        ``path`` is the *current* recursion stack. Frames are pushed on entry
        and popped on exit, so shared (diamond) subproblems stay evaluable
        while genuine cycles are still detected.
        """
        key = (obj, rel)
        if key in path:
            self._diagnostics.add(CYCLE_DETECTED)
            return False
        if depth > self.max_depth:
            self._diagnostics.add(MAX_DEPTH_EXCEEDED)
            return False
        obj_type, _ = _split_ref(obj)
        ns = self.namespaces.get(obj_type)
        if ns is None:
            self._diagnostics.add(UNKNOWN_NAMESPACE)
            return False
        if rel not in ns:
            self._diagnostics.add(UNKNOWN_RELATION)
            return False
        path.add(key)
        try:
            return bool(self._eval_node(obj, rel, subject, ns[rel], path, depth))
        finally:
            path.discard(key)

    # -- public operations --------------------------------------------
    def check(self, obj, rel, subject):
        self._diagnostics = set()
        allowed = self._check_rel(obj, rel, subject, set(), 1)
        return {
            "op": "check",
            "allowed": bool(allowed),
            "diagnostics": sorted(self._diagnostics),
        }

    def _candidate_objects(self, object_type):
        """Collect objects of ``object_type`` reachable in the tuple store.

        Includes objects used as tuple objects *and* plain direct object
        references appearing as tuple subjects (e.g. inherited parents), but
        excludes wildcards and userset fragments.
        """
        candidates = set()
        prefix = object_type + ":"
        for o, _r, s in self.tuples:
            if o.startswith(prefix):
                candidates.add(o)
            if "#" not in s:
                s_type, s_id = _split_ref(s)
                if s_type == object_type and s_id and s_id != "*":
                    candidates.add(s)
        return candidates

    def list_objects(self, object_type, relation, subject):
        objects = []
        for obj in sorted(self._candidate_objects(object_type)):
            if self._check_rel(obj, relation, subject, set(), 1):
                objects.append(obj)
        self._diagnostics = set()
        return {"op": "list_objects", "objects": objects}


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
