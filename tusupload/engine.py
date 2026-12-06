"""Replay a sequence of HTTP requests against an in-memory tus 1.0.0 server.

Implements the tus Resumable Upload Protocol 1.0.0 core together with the
Creation, Creation With Upload, Defer Length, Expiration, Checksum,
Termination and Concatenation extensions used by the repository fixtures.

The replay is deterministic and offline: every request carries a simulation
time ``at`` (seconds). Offsets are counted on the UTF-8 encoded request body
while the reported ``data`` is the collected bytes decoded as UTF-8 text.
"""

import base64
import binascii
import hashlib
import re
from urllib.parse import urlsplit

BASE = "/files"
FIELDS = ("location", "offset", "length", "defer", "expires", "concat")

DEFAULT_MAX_SIZE = 1048576
TUS_VERSION = "1.0.0"
OFFSET_CONTENT_TYPE = "application/offset+octet-stream"
CHECKSUM_ALGORITHMS = ("sha1", "sha256", "md5")
_UINT_RE = re.compile(r"[0-9]+\Z")


class CaseError(ValueError):
    """The input case (or one of its requests) is not a valid schema."""


class ProtocolError(Exception):
    """A request violates the tus protocol; ``status`` is the HTTP code."""

    def __init__(self, status):
        super().__init__(f"tus protocol error: {status}")
        self.status = status


class Headers:
    """Case-insensitive, duplicate-free HTTP header mapping."""

    def __init__(self, raw):
        if not isinstance(raw, dict):
            raise CaseError("headers must be an object")
        self._map = {}
        for key, value in raw.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise CaseError("header names and values must be strings")
            folded = key.lower()
            if folded in self._map:
                raise CaseError(f"duplicate header name (case-insensitive): {key!r}")
            self._map[folded] = value

    def get(self, name, default=None):
        return self._map.get(name.lower(), default)

    def __contains__(self, name):
        return name.lower() in self._map


class Upload:
    """A single resumable upload."""

    def __init__(self, uid, length=None, concat=None, metadata=None, at=0):
        self.id = uid
        #: Declared total byte length, or ``None`` while deferring length.
        self.length = length
        #: Raw ``Upload-Concat`` descriptor (``"partial"`` or ``"final;..."``).
        self.concat = concat
        self.metadata = metadata or {}
        self._chunks = bytearray()
        #: Simulation time of the last successful write (creation or PATCH).
        self.last_write_at = at
        #: A successful PATCH occupies the upload during [patch_at, lock_until).
        self.lock_until = None

    @property
    def offset(self):
        return len(self._chunks)

    @property
    def data_bytes(self):
        return bytes(self._chunks)

    @property
    def is_complete(self):
        return self.length is not None and self.offset >= self.length

    def append(self, chunk):
        self._chunks.extend(chunk)

    def snapshot(self):
        return {
            "id": self.id,
            "offset": self.offset,
            "length": self.length,
            "data": self._chunks.decode("utf-8"),
            "concat": self.concat,
            "metadata": dict(self.metadata),
        }


def bare(status):
    """Response shape for errors and for successes that carry no state."""
    return dict({"status": status}, **{key: None for key in FIELDS})


def parse_uint(value):
    """Parse a tus integer header (ASCII digits only)."""
    if value is None:
        return None
    text = value.strip()
    if not _UINT_RE.match(text):
        raise ProtocolError(400)
    return int(text)


def is_offset_content_type(headers):
    content_type = headers.get("Content-Type")
    if content_type is None:
        return False
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type == OFFSET_CONTENT_TYPE


def parse_metadata(raw):
    """Decode an ``Upload-Metadata`` header into an ordered dict.

    Values are standard-base64 encoded UTF-8 text. A key without a value is
    recorded as ``None``. Malformed base64 or undecodable UTF-8 is a 400.
    """
    if raw is None:
        return {}
    metadata = {}
    for entry in raw.split(","):
        if " " in entry:
            key, encoded = entry.split(" ", 1)
            key = key.strip()
            encoded = encoded.strip()
        else:
            key, encoded = entry.strip(), None
        if not key:
            raise ProtocolError(400)
        if encoded is None or encoded == "":
            metadata[key] = None
            continue
        try:
            decoded = base64.b64decode(encoded, validate=True)
            metadata[key] = decoded.decode("utf-8")
        except (binascii.Error, ValueError):
            raise ProtocolError(400)
    return metadata


def parse_checksum(raw):
    """Parse ``Upload-Checksum: <algorithm> <base64-digest>``."""
    parts = raw.split()
    if len(parts) != 2:
        raise ProtocolError(400)
    algorithm, encoded_digest = parts[0].lower(), parts[1]
    if algorithm not in CHECKSUM_ALGORITHMS:
        raise ProtocolError(400)
    try:
        digest = base64.b64decode(encoded_digest, validate=True)
    except (binascii.Error, ValueError):
        raise ProtocolError(400)
    return algorithm, digest


def verify_checksum(algorithm, expected, body):
    return hashlib.new(algorithm, body).digest() == expected


def resolve_reference(ref):
    """Map a concat reference (writable path or http(s) URL) to a local id."""
    if ref.startswith(("http://", "https://")):
        return urlsplit(ref).path
    path = ref.split("?", 1)[0].split("#", 1)[0]
    if path and not path.startswith("/") and _UINT_RE.match(path):
        path = f"{BASE}/{path}"
    return path


class Server:
    def __init__(self, max_size=DEFAULT_MAX_SIZE, expiration=None):
        self.max_size = max_size
        self.expiration = expiration
        # Insertion-ordered: creation order, deletions remove keys.
        self.uploads = {}
        self._next_id = 0

    # -- response helpers -------------------------------------------------

    def _new_id(self):
        self._next_id += 1
        return f"{BASE}/{self._next_id}"

    def _state_response(self, status, up, at, location=None):
        expires = None
        if self.expiration is not None and not up.is_complete:
            expires = up.last_write_at + self.expiration
        return {
            "status": status,
            "location": location,
            "offset": up.offset,
            "length": up.length,
            "defer": up.length is None,
            "expires": expires,
            "concat": up.concat,
        }

    def _is_expired(self, up, at):
        # Completed uploads never expire; the expiry instant itself counts.
        if self.expiration is None or up.is_complete:
            return False
        return up.last_write_at + self.expiration <= at

    @staticmethod
    def _is_locked(up, at):
        return up.lock_until is not None and at < up.lock_until

    # -- entry point ------------------------------------------------------

    def handle(self, req):
        try:
            return self._handle(req)
        except ProtocolError as exc:
            return bare(exc.status)

    def _handle(self, req):
        headers = Headers(req.get("headers", {}))
        at = req.get("at", 0)
        body = req.get("body", "")
        body_bytes = body.encode("utf-8") if isinstance(body, str) else bytes(body)

        method = req["method"].upper()
        override = headers.get("X-HTTP-Method-Override")
        if override is not None and override.strip():
            method = override.strip().upper()

        # OPTIONS is the capability probe and does not require Tus-Resumable.
        if method == "OPTIONS":
            return bare(204)

        # Every tus request must carry the supported version header.
        if headers.get("Tus-Resumable") != TUS_VERSION:
            return bare(412)

        path = urlsplit(req["path"]).path

        if path == BASE:
            if method != "POST":
                return bare(405)
            return self._create(headers, at, body_bytes)

        up = self.uploads.get(path)
        if up is None:
            return bare(404)

        # Expiration precedes the write lock in the repository's priority.
        if self._is_expired(up, at):
            return bare(410)

        if method == "HEAD":
            return self._state_response(200, up, at)

        if method == "PATCH":
            if self._is_locked(up, at):
                return bare(423)
            return self._patch(up, headers, body_bytes, at, req.get("hold", 0))

        if method == "DELETE":
            if self._is_locked(up, at):
                return bare(423)
            del self.uploads[up.id]
            return bare(204)

        return bare(405)

    # -- creation (POST /files) ------------------------------------------

    def _create(self, headers, at, body):
        concat_raw = headers.get("Upload-Concat")
        defer_raw = headers.get("Upload-Defer-Length")
        defer_length = False
        if defer_raw is not None and defer_raw.strip() == "1":
            defer_length = True
        elif defer_raw is not None:
            raise ProtocolError(400)

        length_raw = headers.get("Upload-Length")

        if concat_raw is not None and concat_raw.strip() == "partial":
            return self._create_partial(headers, length_raw, defer_length, at, body)

        if concat_raw is not None and concat_raw.strip().startswith("final;"):
            # A final upload is assembled from partials and must not declare
            # its own length (the sum of the partials determines it).
            if length_raw is not None:
                raise ProtocolError(400)
            metadata = parse_metadata(headers.get("Upload-Metadata"))
            return self._create_final(concat_raw, metadata, at)

        if concat_raw is not None:
            raise ProtocolError(400)

        # Plain creation: Upload-Length is required unless Defer-Length is used.
        if length_raw is None and not defer_length:
            raise ProtocolError(400)

        if len(body) > 0 and not is_offset_content_type(headers):
            raise ProtocolError(415)

        # 400-class header validation precedes semantic size/checksum checks.
        length = parse_uint(length_raw) if length_raw is not None else None
        metadata = parse_metadata(headers.get("Upload-Metadata"))
        checksum = self._checksum_from_headers(headers)

        if length is not None and length > self.max_size:
            raise ProtocolError(413)
        if length is not None and len(body) > length:
            raise ProtocolError(413)
        if len(body) > self.max_size:
            raise ProtocolError(413)

        if checksum is not None:
            algorithm, digest = checksum
            if not verify_checksum(algorithm, digest, body):
                raise ProtocolError(460)

        uid = self._new_id()
        up = Upload(uid, length=length, concat=None, metadata=metadata, at=at)
        if body:
            up.append(body)
        up.last_write_at = at
        self.uploads[uid] = up
        return self._state_response(201, up, at, location=uid)

    def _create_partial(self, headers, length_raw, defer_length, at, body):
        # Partial uploads are ordinary created uploads marked as concat blocks.
        if length_raw is None and not defer_length:
            raise ProtocolError(400)

        if len(body) > 0 and not is_offset_content_type(headers):
            raise ProtocolError(415)

        length = parse_uint(length_raw) if length_raw is not None else None
        metadata = parse_metadata(headers.get("Upload-Metadata"))
        checksum = self._checksum_from_headers(headers)

        if length is not None and length > self.max_size:
            raise ProtocolError(413)
        if length is not None and len(body) > length:
            raise ProtocolError(413)
        if len(body) > self.max_size:
            raise ProtocolError(413)

        if checksum is not None:
            algorithm, digest = checksum
            if not verify_checksum(algorithm, digest, body):
                raise ProtocolError(460)

        uid = self._new_id()
        up = Upload(uid, length=length, concat="partial", metadata=metadata, at=at)
        if body:
            up.append(body)
        up.last_write_at = at
        self.uploads[uid] = up
        return self._state_response(201, up, at, location=uid)

    def _create_final(self, concat_raw, metadata, at):
        descriptor = concat_raw.strip()
        refs = descriptor[len("final;"):].split()
        if not refs:
            raise ProtocolError(400)

        total_length = 0
        assembled = bytearray()
        for ref in refs:
            ref_path = resolve_reference(ref)
            part = self.uploads.get(ref_path)
            if part is None:
                raise ProtocolError(404)
            if part.concat != "partial":
                # Only marked partial uploads may be concatenated.
                raise ProtocolError(403)
            if not part.is_complete:
                # Every referenced partial must be fully uploaded.
                raise ProtocolError(409)
            total_length += part.length
            assembled.extend(part.data_bytes)

        if total_length > self.max_size:
            raise ProtocolError(413)

        uid = self._new_id()
        up = Upload(
            uid,
            length=total_length,
            concat=concat_raw,
            metadata=metadata,
            at=at,
        )
        up.append(bytes(assembled))
        up.last_write_at = at
        self.uploads[uid] = up
        return self._state_response(201, up, at, location=uid)

    @staticmethod
    def _checksum_from_headers(headers):
        raw = headers.get("Upload-Checksum")
        if raw is None:
            return None
        return parse_checksum(raw)

    # -- chunk upload (PATCH /files/<id>) ---------------------------------

    def _patch(self, up, headers, body, at, hold):
        if not is_offset_content_type(headers):
            raise ProtocolError(415)

        offset = parse_uint(headers.get("Upload-Offset"))
        if offset is None:
            raise ProtocolError(400)

        new_length = None
        length_raw = headers.get("Upload-Length")
        if length_raw is not None:
            new_length = parse_uint(length_raw)
            if up.length is not None and new_length != up.length:
                raise ProtocolError(400)

        checksum = self._checksum_from_headers(headers)

        if offset != up.offset:
            raise ProtocolError(409)

        new_offset = up.offset + len(body)
        effective_length = up.length if new_length is None else new_length
        if effective_length is not None and new_offset > effective_length:
            raise ProtocolError(413)
        if new_length is not None and up.offset > new_length:
            raise ProtocolError(413)
        if new_offset > self.max_size:
            raise ProtocolError(413)

        if checksum is not None:
            algorithm, digest = checksum
            if not verify_checksum(algorithm, digest, body):
                raise ProtocolError(460)

        # Commit only after every validation succeeded.
        up.append(body)
        if new_length is not None:
            up.length = new_length
        up.last_write_at = at
        up.lock_until = at + hold
        return self._state_response(204, up, at)


# -- case loading / evaluation ---------------------------------------------

def load_case(payload):
    if not isinstance(payload, dict):
        raise CaseError("case must be an object")
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        raise CaseError("name must be a non-empty string")
    requests = payload.get("requests")
    if not isinstance(requests, list) or not requests:
        raise CaseError("requests must be a non-empty list")

    previous_at = None
    for idx, req in enumerate(requests):
        if not isinstance(req, dict):
            raise CaseError(f"requests[{idx}] must be an object")
        method = req.get("method")
        path = req.get("path")
        if not isinstance(method, str) or not method:
            raise CaseError(f"requests[{idx}] needs a non-empty method")
        if not isinstance(path, str) or not path:
            raise CaseError(f"requests[{idx}] needs a non-empty path")

        at = req.get("at")
        if not isinstance(at, int) or isinstance(at, bool) or at < 0:
            raise CaseError(f"requests[{idx}].at must be a non-negative integer")
        if previous_at is not None and at < previous_at:
            raise CaseError(f"requests[{idx}].at must be monotonic non-decreasing")
        previous_at = at

        headers = req.get("headers", {})
        if not isinstance(headers, dict):
            raise CaseError(f"requests[{idx}].headers must be an object")
        seen = set()
        for key, value in headers.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise CaseError(f"requests[{idx}].headers must map strings to strings")
            folded = key.lower()
            if folded in seen:
                raise CaseError(f"requests[{idx}] has duplicate header {key!r}")
            seen.add(folded)

        body = req.get("body", "")
        if not isinstance(body, str):
            raise CaseError(f"requests[{idx}].body must be a string")

        hold = req.get("hold", 0)
        if not isinstance(hold, int) or isinstance(hold, bool) or hold < 0:
            raise CaseError(f"requests[{idx}].hold must be a non-negative integer")

    return name, requests


def load_server_config(payload):
    server = payload.get("server")
    if server is None:
        return {"max_size": DEFAULT_MAX_SIZE, "expiration": None}
    if not isinstance(server, dict):
        raise CaseError("server must be an object")

    max_size = server.get("max_size", DEFAULT_MAX_SIZE)
    if not isinstance(max_size, int) or isinstance(max_size, bool) or max_size <= 0:
        raise CaseError("server.max_size must be a positive integer")

    expiration = server.get("expiration", None)
    if expiration is not None and (
        not isinstance(expiration, int) or isinstance(expiration, bool) or expiration <= 0
    ):
        raise CaseError("server.expiration must be a positive integer or null")

    return {"max_size": max_size, "expiration": expiration}


def evaluate_case(payload):
    name, requests = load_case(payload)
    config = load_server_config(payload)
    server = Server(max_size=config["max_size"], expiration=config["expiration"])
    responses = [server.handle(req) for req in requests]
    return {
        "name": name,
        "valid": True,
        "error": None,
        "responses": responses,
        "uploads": [up.snapshot() for up in server.uploads.values()],
    }


__all__ = [
    "BASE",
    "FIELDS",
    "CaseError",
    "ProtocolError",
    "Headers",
    "Upload",
    "Server",
    "bare",
    "load_case",
    "load_server_config",
    "evaluate_case",
]

