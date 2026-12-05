"""Overlay (upper/lower) virtual file system with transactional checkpoints."""
import copy
import posixpath

MAX_SYMLINKS = 40
TYPES = ("file", "dir", "symlink")


class VfsError(ValueError):
    """Input document does not follow the case schema."""


class Reject(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def join(comps):
    return "/" + "/".join(comps)


def split(path):
    return [c for c in path.split("/") if c]


class Node:
    __slots__ = ("type", "content", "target")

    def __init__(self, type_, content="", target=""):
        self.type = type_
        self.content = content
        self.target = target

    def value(self):
        return (self.type, self.content if self.type == "file" else self.target if self.type == "symlink" else None)


class Overlay:
    def __init__(self, lower):
        self.lower = lower
        self.upper = {}
        self.whiteouts = set()
        self._saved = self._state()
        self._baseline = self.snapshot()

    # ------------------------------------------------------------ layers
    def _state(self):
        return copy.deepcopy((self.upper, self.whiteouts))

    def lookup(self, comps):
        if not comps:
            return Node("dir")
        path = join(comps)
        if path in self.upper:
            return self.upper[path]
        if path in self.whiteouts:
            return None
        for i in range(1, len(comps)):
            anc = join(comps[:i])
            if anc in self.whiteouts:
                return None
            up = self.upper.get(anc)
            if up is not None and up.type != "dir":
                return None
        return self.lower.get(path)

    def children(self, comps):
        prefix = join(comps).rstrip("/") + "/"
        names = set()
        for table in (self.upper, self.lower):
            for p in table:
                if p.startswith(prefix) and "/" not in p[len(prefix):]:
                    names.add(p[len(prefix):])
        out = []
        for name in sorted(names):
            node = self.lookup(comps + [name])
            if node is not None:
                out.append((name, node))
        return out

    def snapshot(self):
        view = {}
        stack = [[]]
        while stack:
            comps = stack.pop()
            for name, node in self.children(comps):
                sub = comps + [name]
                view[join(sub)] = node.value()
                if node.type == "dir":
                    stack.append(sub)
        return view

    # ------------------------------------------------------------ resolution
    @staticmethod
    def normalize(path):
        comps = []
        for comp in path.split("/"):
            if comp in ("", "."):
                continue
            if comp == "..":
                if not comps:
                    raise Reject("PATH_ESCAPE")
                comps.pop()
            else:
                comps.append(comp)
        return comps

    def resolve(self, path, follow_final):
        comps = self.normalize(path)
        seen = set()
        i = 0
        while i < len(comps):
            cand = comps[:i + 1]
            last = i == len(comps) - 1
            node = self.lookup(cand)
            if node is None:
                if not last:
                    raise Reject("NOT_FOUND")
                return cand, None
            if node.type == "symlink" and (follow_final or not last):
                key = join(cand)
                if key in seen:
                    raise Reject("SYMLINK_LOOP")
                seen.add(key)
                base = "/" if node.target.startswith("/") else join(comps[:i])
                comps = split(posixpath.normpath(posixpath.join(base, node.target))) + comps[i + 1:]
                i = 0
                continue
            if node.type != "dir" and not last:
                raise Reject("NOT_DIR")
            i += 1
        return comps, self.lookup(comps)

    # ------------------------------------------------------------ mutation helpers
    def _drop_subtree(self, path):
        prefix = path.rstrip("/") + "/"
        for p in [p for p in self.upper if p == path or p.startswith(prefix)]:
            del self.upper[p]
        for p in [p for p in self.whiteouts if p == path or p.startswith(prefix)]:
            self.whiteouts.discard(p)

    def _create(self, comps, node):
        path = join(comps)
        self.whiteouts.discard(path)
        self.upper[path] = node

    # ------------------------------------------------------------ operations
    def op_read(self, path):
        comps, node = self.resolve(path, True)
        if node is None:
            raise Reject("NOT_FOUND")
        if node.type == "dir":
            raise Reject("IS_DIR")
        return {"content": node.content, "layer": "upper" if join(comps) in self.upper else "lower"}

    def op_list(self, path):
        comps, node = self.resolve(path, True)
        if node is None:
            raise Reject("NOT_FOUND")
        if node.type != "dir":
            raise Reject("NOT_DIR")
        return {"entries": [{"name": n, "type": x.type} for n, x in self.children(comps)]}

    def op_stat(self, path, follow):
        comps, node = self.resolve(path, follow)
        if node is None:
            raise Reject("NOT_FOUND")
        return {"resolved": join(comps), "type": node.type}

    def op_write(self, path, content):
        comps, _ = self.resolve(path, True)
        current = self.upper.get(join(comps))
        if not comps or (current is not None and current.type == "dir"):
            raise Reject("IS_DIR")
        self._create(comps, Node("file", content=content))
        return {}

    def op_mkdir(self, path):
        comps, _ = self.resolve(path, False)
        if not comps or join(comps) in self.upper:
            raise Reject("EXISTS")
        self._create(comps, Node("dir"))
        return {}

    def op_symlink(self, path, target):
        comps, _ = self.resolve(path, False)
        if not comps or join(comps) in self.upper:
            raise Reject("EXISTS")
        self._create(comps, Node("symlink", target=target))
        return {}

    def op_delete(self, path, recursive):
        comps, node = self.resolve(path, False)
        if not comps:
            raise Reject("BUSY")
        if node is None:
            raise Reject("NOT_FOUND")
        if node.type == "dir" and self.children(comps) and not recursive:
            raise Reject("NOT_EMPTY")
        target = join(comps)
        copied_up = target in self.upper
        self._drop_subtree(target)
        if not copied_up and target in self.lower:
            self.whiteouts.add(target)
        return {}

    def _changes(self):
        before, after = self._baseline, self.snapshot()
        out = []
        for p in sorted(set(before) | set(after)):
            b, a = before.get(p), after.get(p)
            if b == a:
                continue
            if b is None:
                out.append({"path": p, "change": "added", "type": a[0]})
            elif a is None:
                out.append({"path": p, "change": "deleted", "type": b[0]})
            else:
                out.append({"path": p, "change": "modified", "type": a[0]})
        return out

    def op_commit(self):
        changes = self._changes()
        self._saved = self._state()
        self._baseline = self.snapshot()
        return {"changes": changes}

    def op_rollback(self):
        changes = self._changes()
        self.upper, self.whiteouts = copy.deepcopy(self._saved)
        return {"changes": changes}


# ---------------------------------------------------------------- schema

def _str(value, what, allow_empty=True):
    if not isinstance(value, str) or (not value and not allow_empty):
        raise VfsError(f"{what} must be a {'string' if allow_empty else 'non-empty string'}")
    return value


def _bool(raw, key, default):
    value = raw.get(key, default)
    if not isinstance(value, bool):
        raise VfsError(f"{key} must be a boolean")
    return value


def load_lower(entries):
    if not isinstance(entries, list):
        raise VfsError("lower must be a list")
    table = {}
    for e in entries:
        if not isinstance(e, dict) or e.get("type") not in TYPES:
            raise VfsError("lower entry must be an object with a known type")
        path = _str(e.get("path"), "lower.path", False)
        comps = split(path)
        if not path.startswith("/") or not comps or join(comps) != path or any(c in (".", "..") for c in comps):
            raise VfsError(f"lower path {path!r} is not canonical")
        if path in table:
            raise VfsError(f"lower path {path!r} declared twice")
        if e["type"] == "file":
            node = Node("file", content=_str(e.get("content", ""), "lower.content"))
        elif e["type"] == "symlink":
            node = Node("symlink", target=_str(e.get("target"), "lower.target", False))
        else:
            node = Node("dir")
        table[path] = node
    for path in list(table):
        comps = split(path)
        for i in range(1, len(comps)):
            anc = join(comps[:i])
            if anc in table and table[anc].type != "dir":
                raise VfsError(f"lower ancestor {anc!r} is not a directory")
            table.setdefault(anc, Node("dir"))
    return table


OPS = ("read", "list", "stat", "write", "mkdir", "symlink", "delete", "commit", "rollback")


def run_operation(fs, op):
    if not isinstance(op, dict) or op.get("op") not in OPS:
        raise VfsError("unknown operation")
    kind = op["op"]
    path = None
    if kind not in ("commit", "rollback"):
        path = _str(op.get("path"), "path", False)
        if not path.startswith("/"):
            raise VfsError("path must start with /")
    try:
        if kind == "read":
            extra = fs.op_read(path)
        elif kind == "list":
            extra = fs.op_list(path)
        elif kind == "stat":
            extra = fs.op_stat(path, _bool(op, "follow", True))
        elif kind == "write":
            extra = fs.op_write(path, _str(op.get("content"), "content"))
        elif kind == "mkdir":
            extra = fs.op_mkdir(path)
        elif kind == "symlink":
            extra = fs.op_symlink(path, _str(op.get("target"), "target", False))
        elif kind == "delete":
            extra = fs.op_delete(path, _bool(op, "recursive", False))
        elif kind == "commit":
            extra = fs.op_commit()
        else:
            extra = fs.op_rollback()
    except Reject as exc:
        return {"op": kind, "path": path, "ok": False, "error_code": exc.code}
    return {"op": kind, "path": path, "ok": True, "error_code": None, **extra}


def evaluate_case(payload):
    if not isinstance(payload, dict):
        raise VfsError("case must be an object")
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        raise VfsError("name must be a non-empty string")
    ops = payload.get("ops")
    if not isinstance(ops, list):
        raise VfsError("ops must be a list")
    fs = Overlay(load_lower(payload.get("lower", [])))
    return {"name": name, "valid": True, "error": None, "results": [run_operation(fs, o) for o in ops]}
