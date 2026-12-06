"""Replay a sequence of HTTP requests against an in-memory tus upload server."""

BASE = "/files"
FIELDS = ("location", "offset", "length", "defer", "expires", "concat")


class CaseError(ValueError):
    pass


class Upload:
    def __init__(self, uid, length):
        self.id = uid
        self.length = length
        self.data = ""

    @property
    def offset(self):
        return len(self.data)

    def snapshot(self):
        return {"id": self.id, "offset": self.offset, "length": self.length,
                "data": self.data, "concat": None, "metadata": {}}


def bare(status):
    return dict({"status": status}, **{k: None for k in FIELDS})


def describe(status, up, location=None):
    return {"status": status, "location": location, "offset": up.offset, "length": up.length,
            "defer": False, "expires": None, "concat": None}


class Server:
    def __init__(self):
        self.uploads = {}

    def handle(self, req):
        headers = req.get("headers", {})
        if headers.get("Tus-Resumable") != "1.0.0":
            return bare(412)
        method, path = req["method"], req["path"]
        if path == BASE:
            if method != "POST":
                return bare(405)
            return self.create(headers, req.get("at", 0))
        up = self.uploads.get(path)
        if up is None:
            return bare(404)
        if method == "HEAD":
            return describe(200, up)
        if method == "PATCH":
            return self.patch(up, headers, req.get("body", ""))
        return bare(405)

    def create(self, headers, at):
        raw = headers.get("Upload-Length")
        if raw is None:
            return bare(400)
        try:
            length = int(raw)
        except ValueError:
            return bare(400)
        uid = f"{BASE}/{len(self.uploads) + 1}"
        up = Upload(uid, length)
        self.uploads[uid] = up
        return describe(201, up, location=uid)

    def patch(self, up, headers, body):
        try:
            offset = int(headers.get("Upload-Offset", ""))
        except ValueError:
            return bare(400)
        if offset != up.offset:
            return bare(409)
        if up.offset + len(body) > up.length:
            return bare(400)
        up.data += body
        return describe(204, up)


def load_case(payload):
    if not isinstance(payload, dict):
        raise CaseError("case must be an object")
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        raise CaseError("name must be a non-empty string")
    requests = payload.get("requests")
    if not isinstance(requests, list) or not requests:
        raise CaseError("requests must be a non-empty list")
    for idx, req in enumerate(requests):
        if not isinstance(req, dict) or "method" not in req or "path" not in req:
            raise CaseError(f"requests[{idx}] needs method and path")
    return name, requests


def evaluate_case(payload):
    name, requests = load_case(payload)
    server = Server()
    responses = [server.handle(req) for req in requests]
    return {"name": name, "valid": True, "error": None, "responses": responses,
            "uploads": [up.snapshot() for up in server.uploads.values()]}


__all__ = ["CaseError", "evaluate_case"]
