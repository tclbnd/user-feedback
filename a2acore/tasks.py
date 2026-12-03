"""Strict A2A task lifecycle state machine and incremental artifact assembler.

This module is the protocol foundation:

* :data:`VALID_STATES` / :data:`TERMINAL_STATES` / :data:`TRANSITIONS`
  encode the locked multi-state lifecycle table;
* :class:`TaskStore` owns tasks keyed by globally unique ``taskId`` and
  context -> task-id association lists, and implements the incremental
  artifact chunk assembly protocol (whole-part replacement vs text
  concatenation / data-block append, missing-object and sealed-artifact
  guards);
* the MIME normalization / intersection / scoring helpers used by the
  router live here as well so that artifact ``file`` part validation and
  card routing share one implementation.
"""
import copy
import re

__all__ = [
    "A2AError",
    "VALID_STATES",
    "TERMINAL_STATES",
    "TRANSITIONS",
    "TaskStore",
    "parse_mime",
    "mime_intersects",
    "mime_specificity",
    "best_mime_specificity",
    "mime_match_score",
]


class A2AError(ValueError):
    """Raised on malformed A2A case or schema inputs.

    Protocol rule violations that occur while executing a sequenced case
    are reported as per-operation ``ok: False`` envelopes with an
    ``error_code``; ``A2AError`` is reserved for schema violations which
    invalidate the whole case (``evaluate_case`` turns them into
    ``valid: false`` reports).
    """


# ---------------------------------------------------------------------------
# MIME normalization, intersection and specificity scoring
# ---------------------------------------------------------------------------

_MIME_TOKEN = r"[a-z0-9!#$&^_.+-]+"
_MIME_PART = r"(?:\*|" + _MIME_TOKEN + r")"
_MIME_RE = re.compile(r"^" + _MIME_PART + r"/" + _MIME_PART + r"$")


def parse_mime(text):
    """Normalize a MIME value to a ``(type, subtype)`` tuple.

    Strips optional parameters after ``;``, lowercases and validates the
    token grammar ``[a-z0-9!#$&^_.+-]+`` or ``*`` for each part.  The
    pattern ``*/concrete`` is rejected with :class:`A2AError`.
    """
    if not isinstance(text, str) or not text.strip():
        raise A2AError("invalid MIME type: expected a non-empty string")
    base = text.split(";", 1)[0].strip().lower()
    if "/" not in base:
        raise A2AError(f"invalid MIME type {text!r}: missing '/'")
    raw_type, raw_subtype = base.split("/", 1)
    mtype, subtype = raw_type.strip(), raw_subtype.strip()
    if not _MIME_RE.match(mtype + "/" + subtype):
        raise A2AError(f"invalid MIME type {text!r}: type/subtype token is malformed")
    if mtype == "*" and subtype != "*":
        raise A2AError(f"invalid MIME pattern {text!r}: '*/<concrete>' is not allowed")
    return mtype, subtype


def mime_intersects(parsed_a, parsed_b):
    """Return whether two parsed ``(type, subtype)`` patterns intersect."""
    t1, s1 = parsed_a
    t2, s2 = parsed_b
    type_ok = t1 == "*" or t2 == "*" or t1 == t2
    subtype_ok = s1 == "*" or s2 == "*" or s1 == s2
    return type_ok and subtype_ok


def mime_specificity(parsed_pattern):
    """Specificity score of a card/skill-side pattern.

    ``2`` for concrete ``type/subtype``, ``1`` for ``type/*`` and ``0``
    for ``*/*``.  ``*/concrete`` never reaches here because
    :func:`parse_mime` rejects it.
    """
    mtype, subtype = parsed_pattern
    if mtype == "*" and subtype == "*":
        return 0
    if subtype == "*":
        return 1
    return 2


def best_mime_specificity(modes, requirement):
    """Best specificity among ``modes`` intersecting ``requirement``.

    ``modes`` is an iterable of parsed card/skill-side patterns and
    ``requirement`` a parsed requirement MIME.  Returns ``None`` when no
    mode intersects, otherwise the maximum score in ``0..2`` (a ``*/*``
    match legitimately scores ``0``).
    """
    best = None
    for pattern in modes:
        if mime_intersects(pattern, requirement):
            score = mime_specificity(pattern)
            if best is None or score > best:
                best = score
    return best


def mime_match_score(card_mime, req_mime):
    """Score a card/skill MIME pattern against a requirement MIME.

    Returns the specificity (``2``/``1``/``0``) of ``card_mime`` when the
    patterns intersect, or ``None`` when they do not.  Both arguments are
    MIME strings and are normalized with :func:`parse_mime`.
    """
    card_parsed = parse_mime(card_mime)
    req_parsed = parse_mime(req_mime)
    if not mime_intersects(card_parsed, req_parsed):
        return None
    return mime_specificity(card_parsed)


# ---------------------------------------------------------------------------
# Task lifecycle state machine
# ---------------------------------------------------------------------------

VALID_STATES = (
    "submitted",
    "working",
    "input-required",
    "auth-required",
    "completed",
    "failed",
    "canceled",
    "rejected",
)
TERMINAL_STATES = frozenset(("completed", "failed", "canceled", "rejected"))

# Strict transition table.  Terminal states have no outgoing edges; the
# terminal lock is enforced explicitly before table lookup so that every
# attempt to leave a terminal state yields TERMINAL_STATE_LOCKED.
TRANSITIONS = {
    "submitted": frozenset(("working", "canceled", "failed", "rejected")),
    "working": frozenset(("input-required", "auth-required", "completed", "failed", "canceled")),
    "input-required": frozenset(("working", "canceled", "failed")),
    "auth-required": frozenset(("working", "canceled", "failed")),
}


class TaskStore:
    """Shared store for tasks, contexts and artifacts.

    A single :class:`TaskStore` is used for one sequential case so that
    operations observe exactly the mutations of earlier operations.
    """

    def __init__(self):
        self._tasks = {}          # taskId -> task record (global uniqueness)
        self._contexts = {}       # contextId -> [taskId, ...] creation order

    # -- schema helpers ----------------------------------------------------

    @staticmethod
    def _nonempty_str(value, label):
        if not isinstance(value, str) or not value:
            raise A2AError(f"{label} must be a non-empty string")
        return value

    @staticmethod
    def _strict_bool(value, label, default=False):
        if value is None:
            return default
        if not isinstance(value, bool):
            raise A2AError(f"{label} must be a boolean")
        return value

    @staticmethod
    def _validate_part(part):
        """Validate one artifact part and return a deep copy of it."""
        if not isinstance(part, dict):
            raise A2AError("each artifact part must be a JSON object")
        kind = part.get("kind")
        if kind == "text":
            if not isinstance(part.get("text"), str):
                raise A2AError("a 'text' part requires a string field 'text'")
        elif kind == "data":
            if not isinstance(part.get("data"), dict):
                raise A2AError("a 'data' part requires an object field 'data'")
        elif kind == "file":
            mime = part.get("mimeType")
            uri = part.get("uri")
            if not isinstance(mime, str) or not mime:
                raise A2AError("a 'file' part requires a non-empty 'mimeType'")
            parse_mime(mime)  # raises A2AError for invalid MIME
            if not isinstance(uri, str) or not uri:
                raise A2AError("a 'file' part requires a non-empty 'uri'")
        else:
            raise A2AError(f"artifact part has unsupported kind: {kind!r}")
        return copy.deepcopy(part)

    # -- task lifecycle ----------------------------------------------------

    def create_task(self, task_id, context_id, metadata=None):
        self._nonempty_str(task_id, "taskId")
        self._nonempty_str(context_id, "contextId")
        if metadata is None:
            metadata = {}
        if not isinstance(metadata, dict):
            raise A2AError("metadata must be an object")

        # taskId is globally unique, even across different contextIds.
        if task_id in self._tasks:
            return {
                "op": "create_task",
                "ok": False,
                "error_code": "DUPLICATE_TASK_ID",
                "error": f"taskId {task_id!r} already exists",
                "taskId": task_id,
                "contextId": context_id,
                "state": None,
            }

        task = {
            "taskId": task_id,
            "contextId": context_id,
            "state": "submitted",
            "history": ["submitted"],
            "metadata": copy.deepcopy(metadata),
            "artifacts": {},
        }
        self._tasks[task_id] = task
        # Multiple distinct task ids may share one context; preserve the
        # creation order of task ids inside the context.
        self._contexts.setdefault(context_id, []).append(task_id)

        return {
            "op": "create_task",
            "ok": True,
            "error_code": None,
            "error": None,
            "taskId": task_id,
            "contextId": context_id,
            "state": "submitted",
        }

    def transition(self, task_id, state, message=None):
        self._nonempty_str(task_id, "taskId")
        if not isinstance(state, str) or state not in VALID_STATES:
            raise A2AError(f"state must be a member of VALID_STATES, got {state!r}")
        if message is not None and not isinstance(message, str):
            raise A2AError("transition message must be a string or null")

        task = self._tasks.get(task_id)
        if task is None:
            return {
                "op": "transition",
                "ok": False,
                "error_code": "TASK_NOT_FOUND",
                "error": f"task {task_id!r} not found",
                "taskId": task_id,
                "from_state": None,
                "state": None,
                "terminal": None,
            }

        previous = task["state"]

        # Terminal states are locked: no transition may mutate the task.
        if previous in TERMINAL_STATES:
            return {
                "op": "transition",
                "ok": False,
                "error_code": "TERMINAL_STATE_LOCKED",
                "error": f"task {task_id!r} is already in terminal state {previous!r}",
                "taskId": task_id,
                "from_state": previous,
                "state": state,
                "terminal": True,
            }

        if state not in TRANSITIONS.get(previous, frozenset()):
            # Includes self-transitions such as working -> working.
            return {
                "op": "transition",
                "ok": False,
                "error_code": "INVALID_TRANSITION",
                "error": f"transition {previous!r} -> {state!r} is not allowed",
                "taskId": task_id,
                "from_state": previous,
                "state": state,
                "terminal": False,
            }

        task["state"] = state
        task["history"].append(state)
        # The optional message is accepted by the schema but the state
        # history records state names only, per the output contract.
        return {
            "op": "transition",
            "ok": True,
            "error_code": None,
            "error": None,
            "taskId": task_id,
            "from_state": previous,
            "state": state,
            "terminal": state in TERMINAL_STATES,
        }

    # -- artifact incremental chunks --------------------------------------

    @staticmethod
    def _artifact_failure(code, error, task_id, artifact_id):
        return {
            "op": "artifact_chunk",
            "ok": False,
            "error_code": code,
            "error": error,
            "taskId": task_id,
            "artifactId": artifact_id,
            "closed": None,
            "chunk_count": None,
            "parts": None,
        }

    def artifact_chunk(self, task_id, artifact_id, parts, append=False,
                       last_chunk=False, name=None):
        self._nonempty_str(task_id, "taskId")
        self._nonempty_str(artifact_id, "artifactId")
        append = self._strict_bool(append, "append", False)
        last_chunk = self._strict_bool(last_chunk, "lastChunk", False)
        if not isinstance(parts, list):
            raise A2AError("artifact_chunk.parts must be a list of parts")
        if name is not None and not isinstance(name, str):
            raise A2AError("artifact name must be a string or null")
        incoming = [self._validate_part(part) for part in parts]

        task = self._tasks.get(task_id)
        if task is None:
            return self._artifact_failure(
                "TASK_NOT_FOUND", f"task {task_id!r} not found", task_id, artifact_id)

        current_state = task["state"]
        if current_state in TERMINAL_STATES:
            return self._artifact_failure(
                "TERMINAL_STATE_LOCKED",
                f"task {task_id!r} is in terminal state {current_state!r}",
                task_id, artifact_id)
        if current_state == "submitted":
            return self._artifact_failure(
                "INVALID_ARTIFACT_STATE",
                "artifact chunks are not accepted while the task is 'submitted'",
                task_id, artifact_id)

        artifacts = task["artifacts"]
        artifact = artifacts.get(artifact_id)

        if not append:
            # Whole-block replacement semantics.
            if artifact is None:
                artifact = {
                    "artifactId": artifact_id,
                    "name": name,
                    "closed": bool(last_chunk),
                    "chunk_count": 1,
                    "parts": incoming,
                }
                artifacts[artifact_id] = artifact
            else:
                if artifact["closed"]:
                    return self._artifact_failure(
                        "ARTIFACT_CLOSED",
                        f"artifact {artifact_id!r} is sealed by lastChunk",
                        task_id, artifact_id)
                # Replace the stored parts wholesale with a copy of the
                # incoming parts; count this chunk operation.
                artifact["parts"] = incoming
                artifact["chunk_count"] += 1
                if name is not None:
                    artifact["name"] = name
                if last_chunk:
                    artifact["closed"] = True
        else:
            # Incremental append / concatenation semantics.
            if artifact is None:
                return self._artifact_failure(
                    "ARTIFACT_NOT_FOUND",
                    f"cannot append to missing artifact {artifact_id!r}",
                    task_id, artifact_id)
            if artifact["closed"]:
                return self._artifact_failure(
                    "ARTIFACT_CLOSED",
                    f"artifact {artifact_id!r} is sealed by lastChunk",
                    task_id, artifact_id)

            for part in incoming:
                last_stored = artifact["parts"][-1] if artifact["parts"] else None
                if (
                    part.get("kind") == "text"
                    and last_stored is not None
                    and last_stored.get("kind") == "text"
                ):
                    # Adjacent text chunks merge into one text part.
                    last_stored["text"] = last_stored["text"] + part["text"]
                else:
                    # data/file parts, or text following a non-text part
                    # (or an empty assembly), become a new list element.
                    artifact["parts"].append(part)

            artifact["chunk_count"] += 1
            if last_chunk:
                artifact["closed"] = True

        return {
            "op": "artifact_chunk",
            "ok": True,
            "error_code": None,
            "error": None,
            "taskId": task_id,
            "artifactId": artifact_id,
            "closed": artifact["closed"],
            "chunk_count": artifact["chunk_count"],
            "parts": copy.deepcopy(artifact["parts"]),
        }

    # -- reads -------------------------------------------------------------

    def get_task(self, task_id):
        self._nonempty_str(task_id, "taskId")
        task = self._tasks.get(task_id)
        if task is None:
            return {
                "op": "get_task",
                "ok": False,
                "error_code": "TASK_NOT_FOUND",
                "error": f"task {task_id!r} not found",
                "task": None,
            }

        # Artifacts are exposed sorted by artifactId.
        artifact_snapshot = [
            copy.deepcopy(task["artifacts"][artifact_id])
            for artifact_id in sorted(task["artifacts"])
        ]
        snapshot = {
            "taskId": task["taskId"],
            "contextId": task["contextId"],
            "state": task["state"],
            "terminal": task["state"] in TERMINAL_STATES,
            "history": list(task["history"]),
            "artifacts": artifact_snapshot,
        }
        return {
            "op": "get_task",
            "ok": True,
            "error_code": None,
            "error": None,
            "task": snapshot,
        }

    def get_context(self, context_id):
        self._nonempty_str(context_id, "contextId")
        task_ids = self._contexts.get(context_id, [])
        rows = []
        for task_id in task_ids:
            task = self._tasks[task_id]
            rows.append({
                "taskId": task_id,
                "state": task["state"],
                "terminal": task["state"] in TERMINAL_STATES,
                "artifact_count": len(task["artifacts"]),
            })
        active_tasks = sum(1 for row in rows if not row["terminal"])
        return {
            "op": "get_context",
            "ok": True,
            "error_code": None,
            "error": None,
            "contextId": context_id,
            "total_tasks": len(rows),
            "active_tasks": active_tasks,
            "tasks": rows,
        }
