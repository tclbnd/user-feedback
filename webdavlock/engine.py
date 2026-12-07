"""Replay WebDAV write locks and ``If`` conditional requests.

The model follows the subset of RFC 4918 used by the task:

* §6/§7 locking: lock tokens, exclusive/shared scope, ``Depth: 0`` vs
  ``Depth: infinity`` coverage (segment-boundary path prefixes), timeouts
  expressed as an absolute ``expires`` second, REFRESH and UNLOCK.
* §9 methods: LOCK, UNLOCK, REFRESH (replay extension), PUT, DELETE and
  MOVE with the status vocabulary documented in README.md.
* §10.4 ``If``: whitespace separated conditions, each optionally tagged with
  a resource URI (``</path> (["etag"])``), negated conditions
  (``(Not <token>)``), lock-token conditions and bracketed entity tags
  (``(["etag"])``).  Conditions inside one header are ANDed; the clauses of a
  single tag/list group are ORed.

The replay is deterministic and clocked by the integer ``now`` field of each
operation, so operation records can be replayed and audited.
"""
import re
from urllib.parse import urlparse

STATUS = {
    200: "OK", 201: "CREATED", 204: "NO_CONTENT", 400: "BAD_REQUEST",
    403: "FORBIDDEN", 404: "NOT_FOUND", 409: "CONFLICT",
    412: "PRECONDITION_FAILED", 423: "LOCKED",
}
TOKEN_PREFIX = "urn:uuid:00000000-0000-4000-8000-"
NO_LOCK_TOKEN = "DAV:no-lock"


class LockError(ValueError):
    """Invalid case input (schema / business input error)."""


class IfSyntaxError(LockError):
    """An ``If`` header could not be parsed."""


def is_ancestor(parent, child):
    """Return True when ``child`` is a strict descendant of ``parent``.

    Matching is segment based, so ``/proj/b`` is not an ancestor of
    ``/proj/bc/y.md``.  The root ``/`` is an ancestor of every other path.
    """
    if parent == child:
        return False
    base = parent if parent == "/" else parent.rstrip("/") + "/"
    return child.startswith(base)


def parent_path(path):
    """Immediate parent of an absolute path; ``None`` for the root."""
    if path == "/":
        return None
    parent = path.rsplit("/", 1)[0]
    return parent or "/"


def check_path(path, field="path"):
    """Validate an absolute POSIX-style path with non-empty segments."""
    if not isinstance(path, str) or not path.startswith("/"):
        raise LockError(f"{field} must be an absolute path")
    if path == "/":
        return path
    for segment in path.split("/")[1:]:
        if segment == "" or segment in (".", ".."):
            raise LockError(f"{field} contains an invalid path segment: {path!r}")
    return path


def check_positive_int(value, field):
    if type(value) is not int or value <= 0:
        raise LockError(f"{field} must be a positive integer")
    return value


def _parse_group_body(body):
    """Parse the inside of one parenthesised If condition.

    Returns ``(negated, clauses)`` where each clause is
    ``("etag", '"x1"')`` or ``("lock", "urn:uuid:...")``.
    """
    text = body.strip()
    negated = False
    match = re.match(r"^(?:NOT|Not|not)(?=\s)", text)
    if match:
        negated = True
        text = text[match.end():].strip()
    # Tolerate the RFC-shaped list wrapping, e.g. ``Not (["etag"])``.
    if text.startswith("(") and text.endswith(")"):
        depth = 0
        balanced = True
        for offset, char in enumerate(text):
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0 and offset != len(text) - 1:
                    balanced = False
                    break
        if balanced and depth == 0:
            text = text[1:-1].strip()

    clauses = []
    i, n = 0, len(text)
    while i < n:
        while i < n and text[i] in " \t\r\n,":
            i += 1
        if i >= n:
            break
        char = text[i]
        if char == "<":
            end = text.find(">", i + 1)
            if end == -1:
                raise IfSyntaxError("unterminated lock token in If header")
            clauses.append(("lock", text[i + 1:end]))
            i = end + 1
        elif char == "[":
            end = text.find("]", i + 1)
            if end == -1:
                raise IfSyntaxError("unterminated entity-tag list in If header")
            clauses.append(("etag", text[i + 1:end].strip()))
            i = end + 1
        elif char == '"':
            end = i + 1
            while end < n:
                if text[end] == "\\":
                    end += 2
                    continue
                if text[end] == '"':
                    break
                end += 1
            if end >= n:
                raise IfSyntaxError("unterminated entity tag in If header")
            clauses.append(("etag", text[i:end + 1]))
            i = end + 1
        elif text.startswith("W/", i) or text.startswith("w/", i):
            raise IfSyntaxError("weak entity tags are not supported in If header")
        else:
            raise IfSyntaxError(f"unexpected token in If condition: {text[i:i + 24]!r}")
    if not clauses:
        raise IfSyntaxError("empty condition group in If header")
    return negated, clauses


def parse_if(text):
    """Parse an ``If`` header into a list of condition dictionaries.

    Each condition is ``{"tag": str|None, "negated": bool,
    "clauses": [(kind, value), ...]}``.  A leading ``</path>`` (or
    ``<uri>``) tags the following parenthesised group with another resource.
    """
    if not isinstance(text, str) or not text.strip():
        raise IfSyntaxError("empty If header")
    conditions = []
    i, n = 0, len(text)
    while i < n:
        while i < n and text[i] in " \t\r\n,":
            i += 1
        if i >= n:
            break
        tag = None
        if text[i] == "<":
            end = text.find(">", i + 1)
            if end == -1:
                raise IfSyntaxError("unterminated resource tag in If header")
            tag = text[i + 1:end]
            i = end + 1
            while i < n and text[i] in " \t\r\n,":
                i += 1
        if i >= n or text[i] != "(":
            raise IfSyntaxError("expected a parenthesised condition in If header")
        depth = 0
        end = i
        while end < n:
            if text[end] == "(":
                depth += 1
            elif text[end] == ")":
                depth -= 1
                if depth == 0:
                    break
            end += 1
        if end >= n or text[end] != ")":
            raise IfSyntaxError("unterminated condition group in If header")
        negated, clauses = _parse_group_body(text[i + 1:end])
        conditions.append({"tag": tag, "negated": negated, "clauses": clauses})
        i = end + 1
    if not conditions:
        raise IfSyntaxError("no conditions in If header")
    return conditions


def tag_path(tag):
    """Return the resource path denoted by an If tag."""
    if tag is None:
        return None
    if "://" in tag:
        return urlparse(tag).path or "/"
    return tag


def reply(op, status, lock=None):
    return {
        "op": op, "ok": status < 400, "status": status, "code": STATUS[status],
        "token": lock["token"] if lock else None,
        "expires": lock["expires"] if lock else None,
    }


def validate_case(payload):
    """Validate the documented input schema; raise LockError on violation."""
    if not isinstance(payload, dict):
        raise LockError("input must be a JSON object")
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        raise LockError("name must be a non-empty string")
    operations = payload.get("operations")
    if not isinstance(operations, list) or not operations:
        raise LockError("operations must be a non-empty array")

    resources = payload.get("resources", {})
    if resources is None:
        resources = {}
    if not isinstance(resources, dict):
        raise LockError("resources must be an object of path to ETag or null")
    for path, etag in resources.items():
        check_path(path, "resource path")
        if etag is not None and not isinstance(etag, str):
            raise LockError(f"resource {path!r} etag must be a string or null")
    for path in resources:
        parent = parent_path(path)
        if parent is not None and parent != "/" and parent not in resources:
            raise LockError(f"resource {path!r} is missing parent resource {parent!r}")

    last_now = 0
    for index, request in enumerate(operations):
        if not isinstance(request, dict):
            raise LockError(f"operations[{index}] must be an object")
        op = request.get("op")
        if not isinstance(op, str) or not op:
            raise LockError(f"operations[{index}].op must be a non-empty string")
        check_path(request.get("path"), f"operations[{index}].path")
        now = request.get("now")
        if type(now) is not int or now < 0:
            raise LockError(f"operations[{index}].now must be a non-negative integer")
        if now < last_now:
            raise LockError("operation times must be nondecreasing")
        last_now = now
        header = request.get("if")
        if header is not None and not isinstance(header, str):
            raise LockError(f"operations[{index}].if must be a string or null")

        if op == "LOCK":
            owner = request.get("owner")
            if not isinstance(owner, str) or not owner:
                raise LockError(f"operations[{index}].owner must be a non-empty string")
            scope = request.get("scope", "exclusive")
            if scope not in ("exclusive", "shared"):
                raise LockError(f"operations[{index}].scope must be 'exclusive' or 'shared'")
            depth = request.get("depth", "infinity")
            if depth not in ("0", "infinity"):
                raise LockError(f"operations[{index}].depth must be '0' or 'infinity'")
            check_positive_int(request.get("timeout", 600), f"operations[{index}].timeout")
        elif op == "REFRESH":
            check_positive_int(request.get("timeout", 600), f"operations[{index}].timeout")
        elif op == "UNLOCK":
            token = request.get("token")
            if not isinstance(token, str) or not token:
                raise LockError(f"operations[{index}].token must be a non-empty string")
            owner = request.get("owner")
            if not isinstance(owner, str) or not owner:
                raise LockError(f"operations[{index}].owner must be a non-empty string")
        elif op == "PUT":
            if not isinstance(request.get("etag"), str):
                raise LockError(f"operations[{index}].etag must be a string")
        elif op == "MOVE":
            check_path(request.get("destination"), f"operations[{index}].destination")
            overwrite = request.get("overwrite", True)
            if type(overwrite) is not bool:
                raise LockError(f"operations[{index}].overwrite must be a boolean")
        # Unknown operations are replayed and answered with 400 at runtime.

    return resources, operations


class Replay:
    """Stateful replay of an ordered operation list."""

    def __init__(self, resources):
        self.resources = dict(resources)
        # Active lock records keyed by issued token.
        self.locks = {}
        self.serial = 0

    # ------------------------------------------------------------------ locks
    def active_locks(self, now):
        return [lock for lock in self.locks.values() if lock["expires"] > now]

    @staticmethod
    def covers(lock, path):
        """Whether ``lock`` applies to ``path`` under its depth."""
        root = lock["root"]
        if path == root:
            return True
        if lock["depth"] == "infinity":
            return is_ancestor(root, path)
        return False

    def covering_locks(self, path, now):
        return [lock for lock in self.active_locks(now) if self.covers(lock, path)]

    def subtree_locks(self, path, now):
        """Active locks rooted strictly below ``path`` (recursive delete/move)."""
        return [lock for lock in self.active_locks(now) if is_ancestor(path, lock["root"])]

    def grant_lock(self, op, path, request, now, exists):
        self.serial += 1
        lock = {
            "token": f"{TOKEN_PREFIX}{self.serial:012d}",
            "root": path,
            "scope": request.get("scope", "exclusive"),
            "depth": request.get("depth", "infinity"),
            "owner": request["owner"],
            "expires": now + request.get("timeout", 600),
        }
        self.locks[lock["token"]] = lock
        if not exists:
            # LOCK on a missing resource creates a locked-null resource.
            self.resources[path] = None
        return reply(op, 200 if exists else 201, lock)

    # -------------------------------------------------------------------- If
    def condition_true(self, condition, base_path, now):
        target = tag_path(condition["tag"]) or base_path
        raw = False
        for kind, value in condition["clauses"]:
            if kind == "etag":
                etag = self.resources.get(target)
                if isinstance(etag, str) and value == etag:
                    raw = True
                    break
            elif value == NO_LOCK_TOKEN:
                # Pseudo token: matches when the target has no covering lock.
                if not self.covering_locks(target, now):
                    raw = True
                    break
            else:
                if any(lock["token"] == value for lock in self.covering_locks(target, now)):
                    raw = True
                    break
        return not raw if condition["negated"] else raw

    def if_passes(self, conditions, path, now):
        return all(self.condition_true(condition, path, now) for condition in conditions)

    @staticmethod
    def presented_tokens(conditions):
        tokens = set()
        for condition in conditions:
            # A negated condition asserts absence and never authorises a lock.
            if condition["negated"]:
                continue
            for kind, value in condition["clauses"]:
                if kind == "lock" and value != NO_LOCK_TOKEN:
                    tokens.add(value)
        return tokens

    def enforce_locks(self, op, path, now, conditions, extra_paths=()):
        """Check lock authorisation for a mutating request.

        Returns a failure reply, or ``None`` when every relevant lock is
        covered by a positive lock token in the ``If`` header.
        """
        relevant = {}
        for lock in self.covering_locks(path, now):
            relevant[lock["token"]] = lock
        for lock in self.subtree_locks(path, now):
            relevant[lock["token"]] = lock
        for extra in extra_paths:
            for lock in self.covering_locks(extra, now):
                relevant[lock["token"]] = lock
            for lock in self.subtree_locks(extra, now):
                relevant[lock["token"]] = lock
        if not relevant:
            return None
        presented = self.presented_tokens(conditions) if conditions is not None else set()
        relevant_tokens = set(relevant)
        # An exclusive lock can only be satisfied by its own issued token.
        for token, lock in relevant.items():
            if lock["scope"] == "exclusive" and token not in presented:
                return reply(op, 423)
        # Shared locks are compatible with one another: submitting the token
        # of any relevant lock proves an authorised holder.  With no If token
        # at all (or only non-lock conditions) a protected write is LOCKED.
        if not (presented & relevant_tokens):
            return reply(op, 423)
        return None

    # ------------------------------------------------------------- tree edits
    def delete_subtree(self, path):
        for key in list(self.resources):
            if key == path or is_ancestor(path, key):
                del self.resources[key]
        for token in list(self.locks):
            root = self.locks[token]["root"]
            if root == path or is_ancestor(path, root):
                del self.locks[token]

    def move_subtree(self, source, destination):
        source_items = [(key, value) for key, value in self.resources.items()
                        if key == source or is_ancestor(source, key)]
        source_locks = [lock for lock in self.locks.values()
                        if lock["root"] == source or is_ancestor(source, lock["root"])]

        # Overwrite the destination tree first (its locks are destroyed).
        for key in list(self.resources):
            if key == destination or is_ancestor(destination, key):
                del self.resources[key]
        for token in list(self.locks):
            root = self.locks[token]["root"]
            if root == destination or is_ancestor(destination, root):
                del self.locks[token]

        for key, _ in source_items:
            self.resources.pop(key, None)
        for lock in source_locks:
            self.locks.pop(lock["token"], None)

        for key, value in source_items:
            self.resources[destination + key[len(source):]] = value
        for lock in source_locks:
            root = lock["root"]
            lock["root"] = destination + root[len(source):]
            self.locks[lock["token"]] = lock

    # ------------------------------------------------------------------ apply
    def apply(self, request):
        op = request["op"]
        path = request["path"]
        now = request["now"]
        exists = path == "/" or path in self.resources
        parent = parent_path(path)

        if op == "LOCK":
            same_root = [lock for lock in self.active_locks(now) if lock["root"] == path]
            wanted_scope = request.get("scope", "exclusive")
            if same_root and (
                wanted_scope == "exclusive"
                or any(lock["scope"] == "exclusive" for lock in same_root)
            ):
                return reply(op, 423)
            if parent is not None and parent != "/" and parent not in self.resources:
                return reply(op, 409)
            return self.grant_lock(op, path, request, now, exists)

        if op == "UNLOCK":
            lock = next(
                (lock for lock in self.active_locks(now)
                 if lock["root"] == path and lock["token"] == request["token"]),
                None,
            )
            if lock is None:
                return reply(op, 409)
            if lock["owner"] != request["owner"]:
                return reply(op, 403)
            del self.locks[lock["token"]]
            return reply(op, 204)

        if op == "REFRESH":
            conditions = None
            header = request.get("if")
            if header is not None:
                try:
                    conditions = parse_if(header)
                except IfSyntaxError:
                    return reply(op, 400)
            candidates = [lock for lock in self.active_locks(now) if lock["root"] == path]
            target = None
            if conditions is not None:
                tokens = self.presented_tokens(conditions)
                target = next((lock for lock in candidates if lock["token"] in tokens), None)
                if target is None and tokens:
                    return reply(op, 412)
            if target is None:
                if len(candidates) == 1:
                    target = candidates[0]
                elif candidates:
                    # The schema addresses REFRESH by path only; with several
                    # shared locks at one root refresh the earliest issued one.
                    target = min(candidates, key=lambda lock: lock["token"])
            if target is None:
                return reply(op, 409)
            target["expires"] = now + request.get("timeout", 600)
            return reply(op, 200, target)

        # Conditional-request + lock gate for the mutating methods.
        conditions = None
        header = request.get("if")
        if header is not None:
            try:
                conditions = parse_if(header)
            except IfSyntaxError:
                return reply(op, 400)
            if not self.if_passes(conditions, path, now):
                return reply(op, 412)

        if op == "PUT":
            blocked = self.enforce_locks(op, path, now, conditions)
            if blocked is not None:
                return blocked
            if path == "/":
                return reply(op, 403)
            if parent is not None and parent != "/" and parent not in self.resources:
                return reply(op, 409)
            created = path not in self.resources
            self.resources[path] = request["etag"]
            return reply(op, 201 if created else 204)

        if op == "DELETE":
            blocked = self.enforce_locks(op, path, now, conditions)
            if blocked is not None:
                return blocked
            if path == "/":
                return reply(op, 403)
            if path not in self.resources:
                return reply(op, 404)
            self.delete_subtree(path)
            return reply(op, 204)

        if op == "MOVE":
            destination = request["destination"]
            extra = [destination]
            blocked = self.enforce_locks(op, path, now, conditions, extra_paths=extra)
            if blocked is not None:
                return blocked
            if path == "/" or destination == "/":
                return reply(op, 403)
            if path not in self.resources:
                return reply(op, 404)
            if destination == path:
                return reply(op, 204)
            if is_ancestor(path, destination):
                # Cannot move a resource into its own descendant.
                return reply(op, 403)
            dest_parent = parent_path(destination)
            if dest_parent is not None and dest_parent != "/" and dest_parent not in self.resources:
                return reply(op, 409)
            destination_exists = destination in self.resources
            if destination_exists and request.get("overwrite", True) is False:
                return reply(op, 412)
            self.move_subtree(path, destination)
            return reply(op, 204 if destination_exists else 201)

        return reply(op, 400)


def evaluate_case(payload):
    resources, operations = validate_case(payload)
    replay = Replay(resources)
    results = []
    for request in operations:
        results.append(replay.apply(request))

    final_now = operations[-1]["now"]
    locks = [
        {
            "token": lock["token"],
            "root": lock["root"],
            "scope": lock["scope"],
            "depth": lock["depth"],
            "owner": lock["owner"],
            "expires": lock["expires"],
        }
        for lock in replay.locks.values()
        if lock["expires"] > final_now
    ]
    locks.sort(key=lambda lock: (lock["root"], lock["token"]))

    resources_out = [
        {"path": path, "etag": etag}
        for path, etag in sorted(replay.resources.items())
        if path != "/"
    ]
    return {
        "name": payload["name"],
        "valid": True,
        "error": None,
        "results": results,
        "locks": locks,
        "resources": resources_out,
    }
