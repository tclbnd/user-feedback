"""Replay basic WebDAV requests against a resource map."""
import re

STATUS = {
    200: "OK", 201: "CREATED", 204: "NO_CONTENT", 400: "BAD_REQUEST",
    403: "FORBIDDEN", 404: "NOT_FOUND", 409: "CONFLICT",
    412: "PRECONDITION_FAILED", 423: "LOCKED",
}
TOKEN_PREFIX = "urn:uuid:00000000-0000-4000-8000-"


class LockError(ValueError):
    """Invalid case input."""


def is_ancestor(parent, child):
    return child.startswith(parent.rstrip("/") + "/") and child != parent


def parse_if(text):
    match = re.fullmatch(r"\s*\(<([^>]+)>\)\s*", text)
    if match is None:
        raise LockError("expected a single token condition")
    return [(None, [(False, "token", match[1])])]


def reply(op, status, lock=None):
    return {
        "op": op, "ok": status < 400, "status": status, "code": STATUS[status],
        "token": lock["token"] if lock else None,
        "expires": lock["expires"] if lock else None,
    }


class Replay:
    def __init__(self, resources):
        self.resources = dict(resources)
        self.locks = {}
        self.serial = 0

    def apply(self, request):
        op, path, now = (request[key] for key in ("op", "path", "now"))
        lock = self.locks.get(path)
        exists = path == "/" or path in self.resources
        parent = path.rsplit("/", 1)[0] or "/"

        if op == "LOCK":
            if lock:
                return reply(op, 423)
            if parent != "/" and parent not in self.resources:
                return reply(op, 409)
            self.serial += 1
            lock = {
                "token": f"{TOKEN_PREFIX}{self.serial:012d}", "root": path,
                "scope": request.get("scope", "exclusive"), "depth": request.get("depth", "infinity"),
                "owner": request["owner"], "expires": now + request.get("timeout", 600),
            }
            self.locks[path] = lock
            if not exists:
                self.resources[path] = None
            return reply(op, 200 if exists else 201, lock)

        if op == "UNLOCK":
            if not lock or lock["token"] != request["token"]:
                return reply(op, 409)
            if lock["owner"] != request["owner"]:
                return reply(op, 403)
            del self.locks[path]
            return reply(op, 204)

        header = request.get("if")
        if header is not None:
            try:
                token = parse_if(header)[0][1][0][2]
            except LockError:
                return reply(op, 400)
            if not lock or token != lock["token"]:
                return reply(op, 412)
        elif lock:
            return reply(op, 423)

        if op == "PUT":
            if path == "/":
                return reply(op, 403)
            if parent != "/" and parent not in self.resources:
                return reply(op, 409)
            self.resources[path] = request["etag"]
            return reply(op, 204 if exists else 201)
        if op == "DELETE":
            if path == "/":
                return reply(op, 403)
            if not exists:
                return reply(op, 404)
            del self.resources[path]
            self.locks.pop(path, None)
            return reply(op, 204)
        return reply(op, 400)


def evaluate_case(payload):
    name, operations = payload["name"], payload["operations"]
    if not isinstance(name, str) or not name or not isinstance(operations, list) or not operations:
        raise LockError("expected a name and at least one operation")

    replay = Replay(payload.get("resources", {}))
    results = []
    last = 0
    for request in operations:
        path, now = request["path"], request["now"]
        if not isinstance(path, str) or not path.startswith("/"):
            raise LockError("expected an absolute path")
        if type(now) is not int or now < last:
            raise LockError("operation times must be nondecreasing")
        results.append(replay.apply(request))
        last = now

    resources = [{"path": path, "etag": etag} for path, etag in sorted(replay.resources.items())]
    locks = [replay.locks[path] for path in sorted(replay.locks)]
    return dict(name=name, valid=True, error=None, results=results, locks=locks, resources=resources)
