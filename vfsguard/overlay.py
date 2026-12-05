"""Overlay (upper/lower) virtual file system with transactional checkpoints.

The merged view follows the Linux kernel *Overlay Filesystem* documentation
(Documentation/filesystems/overlayfs.rst):

* writes only ever touch the writable upper layer; rewriting a lower file
  copies it up;
* removing a name that exists in a lower layer leaves a whiteout, even when an
  upper copy of the name already exists;
* creating a directory on top of a whiteout yields an opaque directory whose
  lower counterpart stays hidden;
* an upper non-directory entry masks a lower entry of the same name together
  with its whole subtree.

Path resolution follows path_resolution(7): components are walked one at a
time, intermediate symlinks are always followed and ".." acts on the
physically resolved directory.  A walk that would leave the sandbox root is
rejected with PATH_ESCAPE and more than MAX_SYMLINKS (Linux MAXSYMLINKS=40)
symlink traversals in one resolution are rejected with SYMLINK_LOOP.
"""
import copy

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


def tokens(path):
    """Lexical components of an input path.

    Empty segments and "." carry no meaning for resolution; ".." is kept
    because it must act on the *resolved* directory stack rather than being
    lexically collapsed before symlinks are walked.
    """
    return [c for c in path.split("/") if c and c != "."]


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
        self.opaques = set()
        self._saved = self._state()
        self._baseline = self.snapshot()

    # ------------------------------------------------------------ layers
    def _state(self):
        return copy.deepcopy((self.upper, self.whiteouts, self.opaques))

    def _restore(self, state):
        self.upper, self.whiteouts, self.opaques = copy.deepcopy(state)

    def lookup(self, comps):
        """Merged-view lookup of a canonical component sequence.

        Returns the visible Node or None when the name is hidden or absent.
        Mirrors overlayfs: an exact upper entry wins; a whiteout hides the
        name; an opaque upper directory hides every lower name below it; an
        upper non-directory ancestor masks the whole lower subtree.  A lower
        name that exists only as an ancestor of declared entries is an
        implicit directory.
        """
        if not comps:
            return Node("dir")
        path = join(comps)
        if path in self.upper:
            return self.upper[path]
        if path in self.whiteouts:
            return None
        for i in range(1, len(comps)):
            anc = join(comps[:i])
            if anc in self.opaques or anc in self.whiteouts:
                return None
            up = self.upper.get(anc)
            if up is not None and up.type != "dir":
                return None
        if path in self.lower:
            return self.lower[path]
        prefix = path + "/"
        if any(p.startswith(prefix) for p in self.lower):
            return Node("dir")
        return None

    def children(self, comps):
        prefix = "/" if not comps else join(comps) + "/"
        names = set()
        for table in (self.upper, self.lower):
            for p in table:
                if p.startswith(prefix) and "/" not in p[len(prefix):]:
                    names.add(p[len(prefix):])
        # Implicit lower ancestor directories (declared only via descendants).
        for p in self.lower:
            if p.startswith(prefix):
                tail = p[len(prefix):]
                if "/" in tail:
                    names.add(tail.split("/", 1)[0])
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
    def resolve(self, path, follow_final):
        """Resolve *path* against the merged view.

        Returns ``(components, node)``; node is None for a non-existent final
        component.  Intermediate symlinks are always followed; the final
        component is only followed when follow_final is true, per
        path_resolution(7).
        """
        return self._walk(tokens(path), [], follow_final, 0)

    def _walk(self, names, dircomps, follow_final, links):
        """Walk *names* against the resolved physical directory *dircomps*.

        The physical stack never holds a symlink name.  When a symlink is
        followed its target tokens are walked from the directory containing
        the link (or from the sandbox root for an absolute target), without
        lexical normalization: ".." is applied component by component to the
        physical stack, so crossing the sandbox root is detected instead of
        being silently collapsed.
        """
        if not names:
            return dircomps, self.lookup(dircomps)
        name = names[0]
        rest = names[1:]
        last = not rest
        if name == "..":
            if not dircomps:
                raise Reject("PATH_ESCAPE")
            return self._walk(rest, dircomps[:-1], follow_final, links)
        cand = dircomps + [name]
        node = self.lookup(cand)
        if node is None:
            if last:
                return cand, None
            # path_resolution(7): a missing intermediate component fails the
            # walk with ENOENT (only a missing final name is creatable).
            raise Reject("NOT_FOUND")
        if node.type == "symlink" and (follow_final or not last):
            links += 1
            if links > MAX_SYMLINKS:
                raise Reject("SYMLINK_LOOP")
            target_names = tokens(node.target)
            if node.target.startswith("/"):
                anchor = []
            else:
                anchor = list(dircomps)
            loc, target_node = self._walk(target_names, anchor, True, links)
            if not rest:
                return loc, target_node
            return self._walk(rest, loc, follow_final, links)
        if node.type != "dir" and not last:
            raise Reject("NOT_DIR")
        return self._walk(rest, cand, follow_final, links)

    # ------------------------------------------------------------ mutation helpers
    def _drop_subtree(self, path):
        prefix = path + "/"
        for p in [p for p in self.upper if p == path or p.startswith(prefix)]:
            del self.upper[p]
        for p in [p for p in self.whiteouts if p == path or p.startswith(prefix)]:
            self.whiteouts.discard(p)
        for p in [p for p in self.opaques if p == path or p.startswith(prefix)]:
            self.opaques.discard(p)

    def _create(self, comps, node, opaque=False):
        path = join(comps)
        self.whiteouts.discard(path)
        if opaque:
            self.opaques.add(path)
        else:
            self.opaques.discard(path)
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
        comps, node = self.resolve(path, True)
        if not comps:
            raise Reject("IS_DIR")
        if node is not None and node.type == "dir":
            raise Reject("IS_DIR")
        # A dangling symlink as the final component resolves to its target;
        # the file gets created at that target location.
        self._create(comps, Node("file", content=content))
        return {}

    def op_mkdir(self, path):
        comps, node = self.resolve(path, False)
        if not comps:
            raise Reject("EXISTS")
        if node is not None:
            raise Reject("EXISTS")
        target = join(comps)
        # A directory recreated where a lower name is hidden must be opaque so
        # that the lower counterpart and its children stay invisible.
        self._create(comps, Node("dir"),
                     opaque=target in self.whiteouts or target in self.lower)
        return {}

    def op_symlink(self, path, target):
        comps, node = self.resolve(path, False)
        if not comps:
            raise Reject("EXISTS")
        if node is not None:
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
        self._drop_subtree(target)
        # overlayfs whiteout semantics: a name that exists in a lower layer is
        # whited out whether or not an upper copy was also removed.
        if target in self.lower:
            self.whiteouts.add(target)
        return {}

    def _changes(self):
        before, after = self._baseline, self.snapshot()
        out = []
        # Compare component sequences by Unicode code point, segment by
        # segment, rather than using the raw string ordering.
        for p in sorted(set(before) | set(after), key=split):
            b, a = before.get(p), after.get(p)
            if b == a:
                continue
            if b is None:
                out.append({"path": p, "change": "added", "type": a[0]})
            elif a is None:
                out.append({"path": p, "change": "deleted", "type": b[0]})
            elif b[0] != a[0]:
                out.append({"path": p, "change": "replaced", "type": a[0]})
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
        self._restore(self._saved)
        # The checkpoint remains the last committed state, so the baseline
        # must describe that state again for the next change list.
        self._baseline = self.snapshot()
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
    # Snapshot before the call so a late rejection restores the full state:
    # a failed operation must never leave partial writes behind.
    saved = fs._state()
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
        fs._restore(saved)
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
