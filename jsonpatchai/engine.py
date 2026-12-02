"""Atomic Agent state transaction engine.

Implements the three standards the state machine persistence layer relies on:

* RFC 6901 - JSON Pointer: ``~0``/``~1`` escaping, empty pointer (root),
  empty reference token (``"/"`` -> key ``""``) and strict array index
  validation (no leading zeros / signs; ``"-"`` only for ``add`` append).
* RFC 6902 - JSON Patch: all six operations ``add``, ``remove``,
  ``replace``, ``move``, ``copy`` and ``test``.  A patch is applied to a
  private deep copy and returned only when every step succeeds; inside
  :func:`evaluate_case` a failing transaction additionally restores the
  pre-transaction snapshot, giving whole-transaction atomic rollback.
* RFC 7396 - JSON Merge Patch: recursive object merge, ``null`` deletes a
  member, arrays/scalars/``null`` at patch level overwrite wholesale.

The module is zero-dependency and runs on Python 3.9.
"""

import copy
import hashlib
import json
import re

__all__ = [
    "PatchError",
    "state_fingerprint",
    "parse_json_pointer",
    "json_equal",
    "apply_json_patch",
    "apply_merge_patch",
    "evaluate_case",
]


class PatchError(ValueError):
    """A JSON Pointer / JSON Patch operation could not be applied.

    ``step`` is the 0-based index of the failing operation inside the patch,
    or ``None`` when the patch document itself is malformed before any step
    is executed.
    """

    def __init__(self, message, step=None):
        super().__init__(message)
        self.step = step


# Sentinel marking that a pointer resolves to the document root.
_ROOT = object()

# RFC 6901 array index: "0" or a non-zero digit followed by digits only.
_INDEX_RE = re.compile(r"^(?:0|[1-9][0-9]*)$")


def state_fingerprint(state):
    """First 16 lowercase hex chars of SHA-256 over canonical JSON."""
    raw = json.dumps(
        state,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# RFC 6901 JSON Pointer
# ---------------------------------------------------------------------------

def _unescape_token(raw, pointer, step):
    """Decode one reference token (``~1`` -> ``/``, ``~0`` -> ``~``).

    A ``~`` not followed by ``0`` or ``1`` is an invalid escape sequence.
    """
    out = []
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch == "~":
            if i + 1 >= len(raw) or raw[i + 1] not in ("0", "1"):
                raise PatchError(
                    "Invalid JSON Pointer %r: '~' must be escaped as '~0' or "
                    "'~1' in reference token %r" % (pointer, raw),
                    step=step,
                )
            out.append("~" if raw[i + 1] == "0" else "/")
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def parse_json_pointer(pointer, step=None):
    """Parse an RFC 6901 pointer into decoded reference tokens.

    The empty string yields ``[]`` (the whole document).  A non-empty pointer
    must start with ``"/"``.  Escaping is decoded strictly.
    """
    if not isinstance(pointer, str):
        raise PatchError(
            "JSON Pointer must be a string, got %s" % _json_type_name(pointer),
            step=step,
        )
    if pointer == "":
        return []
    if not pointer.startswith("/"):
        raise PatchError(
            "Invalid JSON Pointer %r: a non-empty pointer must start with '/'"
            % pointer,
            step=step,
        )
    # "/a/b".split("/")[1:] -> ["a", "b"]; "/" -> [""] (empty token).
    return [_unescape_token(raw, pointer, step) for raw in pointer.split("/")[1:]]


def _array_index(token, size, pointer, step, *, allow_dash):
    """Validate a reference token used as an array index.

    With ``allow_dash=True`` (the final token of an ``add`` path), ``"-"``
    denotes the append position and resolves to ``size``; a numeric index may
    equal ``size`` (insert at the end).  Otherwise the index must be a
    canonical decimal integer in ``[0, size)``.
    """
    if token == "-":
        if allow_dash:
            return size
        raise PatchError(
            "Invalid array index '-' in pointer %r: '-' denotes a nonexistent "
            "trailing element and is only valid as the final token of an "
            "'add' operation" % pointer,
            step=step,
        )
    if not _INDEX_RE.match(token):
        raise PatchError(
            "Invalid array index %r in pointer %r: array indices must be "
            "canonical decimal integers without leading zeros, signs or "
            "decimal points" % (token, pointer),
            step=step,
        )
    index = int(token)
    if allow_dash:
        if index > size:
            raise PatchError(
                "Array index %d is out of range for array of length %d in "
                "pointer %r (add accepts 0..%d)" % (index, size, pointer, size),
                step=step,
            )
        return index
    if index >= size:
        raise PatchError(
            "Array index %d is out of range for array of length %d in pointer %r"
            % (index, size, pointer),
            step=step,
        )
    return index


def _json_type_name(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _descend(container, token, position, pointer, step):
    """Walk one pointer token for a read/resolve operation (must exist)."""
    if isinstance(container, dict):
        if token not in container:
            raise PatchError(
                "JSON Pointer %r cannot be resolved: object has no member %r "
                "(token %d)" % (pointer, token, position),
                step=step,
            )
        return container[token]
    if isinstance(container, list):
        index = _array_index(token, len(container), pointer, step, allow_dash=False)
        return container[index]
    raise PatchError(
        "JSON Pointer %r cannot descend through %s at token %r (position %d)"
        % (pointer, _json_type_name(container), token, position),
        step=step,
    )


def _resolve(doc, tokens, pointer, step):
    """Resolve decoded tokens to the referenced value (all tokens exist)."""
    current = doc
    for position, token in enumerate(tokens):
        current = _descend(current, token, position, pointer, step)
    return current


def _locate_parent(doc, tokens, pointer, step, *, for_add):
    """Locate the container holding the final pointer token.

    Returns ``(parent, key)`` where ``key`` is a dict member name (``str``)
    or a list index (``int``).  For the root pointer (no tokens) returns
    ``(_ROOT, None)``.
    """
    if not tokens:
        return _ROOT, None
    parent = doc
    # Every token except the last one must traverse an existing location;
    # "-" is never valid in a prefix.
    for position, token in enumerate(tokens[:-1]):
        parent = _descend(parent, token, position, pointer, step)
    last = tokens[-1]
    if isinstance(parent, dict):
        return parent, last
    if isinstance(parent, list):
        return parent, _array_index(
            last, len(parent), pointer, step, allow_dash=for_add
        )
    raise PatchError(
        "JSON Pointer %r cannot target token %r: its parent is %s"
        % (pointer, last, _json_type_name(parent)),
        step=step,
    )


# ---------------------------------------------------------------------------
# JSON equality (RFC 6902 test uses JSON data-model equality)
# ---------------------------------------------------------------------------

def json_equal(a, b):
    """Deep equality for JSON values.

    Booleans are distinct from numbers (``true != 1``) while integer and
    floating numbers compare numerically (``1 == 1.0``), matching the JSON
    number data model used by the workflow fixture's ``test`` steps.
    """
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, dict) and isinstance(b, dict):
        if len(a) != len(b):
            return False
        for key, value in a.items():
            if key not in b or not json_equal(value, b[key]):
                return False
        return True
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(
            json_equal(x, y) for x, y in zip(a, b)
        )
    if a is None or b is None:
        return a is None and b is None
    if type(a) is not type(b):
        return False
    return a == b


def _compact_json(value):
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return repr(value)


# ---------------------------------------------------------------------------
# RFC 6902 JSON Patch
# ---------------------------------------------------------------------------

def apply_json_patch(doc, patch):
    """Apply an RFC 6902 patch to ``doc`` atomically.

    The input document is never mutated: the patch runs on a private deep
    copy and the resulting document is returned.  If any operation fails,
    :class:`PatchError` is raised with ``step`` set to the failing 0-based
    operation index (or ``None`` for a malformed patch envelope).
    """
    if not isinstance(patch, list):
        raise PatchError("JSON Patch must be a JSON array of operations", step=None)

    work = copy.deepcopy(doc)
    for step, operation in enumerate(patch):
        if not isinstance(operation, dict):
            raise PatchError(
                "Patch operation at step %d must be a JSON object" % step,
                step=step,
            )
        op = operation.get("op")
        if not isinstance(op, str) or not op:
            raise PatchError(
                "Patch operation at step %d is missing a valid string 'op'"
                % step,
                step=step,
            )
        path = operation.get("path")
        if not isinstance(path, str):
            raise PatchError(
                "Operation %r at step %d requires a string 'path'" % (op, step),
                step=step,
            )
        try:
            work = _apply_operation(work, operation, op, path, step)
        except PatchError:
            raise
        except Exception as exc:  # keep every step failure transactional
            raise PatchError(
                "Operation %r at step %d failed: %s" % (op, step, exc),
                step=step,
            ) from exc
    return work


def _require_value(operation, op, step):
    if "value" not in operation:
        raise PatchError(
            "The '%s' operation at step %d requires a 'value' member"
            % (op, step),
            step=step,
        )
    return copy.deepcopy(operation["value"])


def _add_at(doc, path, tokens, value, step):
    """RFC 6902 add primitive; ``value`` is stored (caller copies)."""
    if not tokens:
        # Adding at the root pointer replaces the whole document.
        return value
    parent, key = _locate_parent(doc, tokens, path, step, for_add=True)
    if isinstance(parent, dict):
        # Per RFC 6902, adding to an existing object member replaces it.
        parent[key] = value
    else:
        parent.insert(key, value)
    return doc


def _remove_at(doc, path, tokens, step):
    if not tokens:
        raise PatchError(
            "Remove at step %d cannot remove the document root (path %r)"
            % (step, path),
            step=step,
        )
    parent, key = _locate_parent(doc, tokens, path, step, for_add=False)
    if isinstance(parent, dict):
        if key not in parent:
            raise PatchError(
                "Remove at step %d failed: object member %r does not exist at "
                "pointer %r" % (step, key, path),
                step=step,
            )
        del parent[key]
    else:
        parent.pop(key)
    return doc


def _apply_operation(doc, operation, op, path, step):
    tokens = parse_json_pointer(path, step)

    if op == "add":
        value = _require_value(operation, "add", step)
        return _add_at(doc, path, tokens, value, step)

    if op == "remove":
        return _remove_at(doc, path, tokens, step)

    if op == "replace":
        value = _require_value(operation, "replace", step)
        if not tokens:
            # Replace at the root pointer swaps the whole document.
            return value
        parent, key = _locate_parent(doc, tokens, path, step, for_add=False)
        if isinstance(parent, dict):
            if key not in parent:
                raise PatchError(
                    "Replace at step %d failed: object member %r does not exist "
                    "at pointer %r (replace targets an existing location)"
                    % (step, key, path),
                    step=step,
                )
            parent[key] = value
        else:
            parent[key] = value
        return doc

    if op == "test":
        expected = _require_value(operation, "test", step)
        actual = _resolve(doc, tokens, path, step)
        if not json_equal(actual, expected):
            raise PatchError(
                "Test at step %d failed: value at pointer %r is %s but patch "
                "expected %s"
                % (step, path, _compact_json(actual), _compact_json(expected)),
                step=step,
            )
        return doc

    if op == "copy":
        from_path = operation.get("from")
        if not isinstance(from_path, str):
            raise PatchError(
                "Copy operation at step %d requires a string 'from' pointer"
                % step,
                step=step,
            )
        from_tokens = parse_json_pointer(from_path, step)
        source = _resolve(doc, from_tokens, from_path, step)
        # Deep copy so the copied subtree is independent of the source.
        return _add_at(doc, path, tokens, copy.deepcopy(source), step)

    if op == "move":
        from_path = operation.get("from")
        if not isinstance(from_path, str):
            raise PatchError(
                "Move operation at step %d requires a string 'from' pointer"
                % step,
                step=step,
            )
        from_tokens = parse_json_pointer(from_path, step)
        # Resolve first so a missing source fails before any mutation.
        source = _resolve(doc, from_tokens, from_path, step)
        # RFC 6902: move is functionally remove(from) followed by add(path)
        # with the removed value.  Sequential semantics matter for array
        # indices (removal shifts later indices).
        doc = _remove_at(doc, from_path, from_tokens, step)
        doc = _add_at(doc, path, tokens, copy.deepcopy(source), step)
        return doc

    raise PatchError(
        "Unsupported JSON Patch operation %r at step %d; expected one of "
        "add, remove, replace, move, copy, test" % (op, step),
        step=step,
    )


# ---------------------------------------------------------------------------
# RFC 7396 JSON Merge Patch
# ---------------------------------------------------------------------------

def apply_merge_patch(target, patch):
    """Apply an RFC 7396 merge patch and return the merged document.

    * An object patch is merged recursively into an object target (a
      non-object target is treated as ``{}``).
    * A ``null`` patch value deletes the corresponding target member.
    * Any non-object patch (including ``null`` at the top level, arrays and
      scalars) overwrites the target wholesale.

    Neither argument is mutated; the returned document is fully independent.
    """
    return _merge_patch(copy.deepcopy(target), patch)


def _merge_patch(target, patch):
    if isinstance(patch, dict):
        if not isinstance(target, dict):
            target = {}
        for key, value in patch.items():
            if value is None:
                # RFC 7396: null means "remove this member".
                target.pop(key, None)
            else:
                target[key] = _merge_patch(target.get(key), value)
        return target
    # Arrays, scalars and null replace the target entirely (deep-copied so
    # the result never aliases the caller's patch document).
    return copy.deepcopy(patch)


# ---------------------------------------------------------------------------
# Case / transaction orchestration
# ---------------------------------------------------------------------------

def _result_record(tx_id, mode, committed, failed_step, error, state):
    return {
        "id": tx_id,
        "mode": mode,
        "committed": committed,
        "failed_step": failed_step,
        "error": error,
        "state_sha256_prefix": state_fingerprint(state),
    }


def evaluate_case(case):
    """Evaluate a case document and return the ordered transaction report."""
    if not isinstance(case, dict) or "initial_state" not in case:
        raise ValueError("Case must be a JSON object with 'initial_state'")
    transactions = case.get("transactions")
    if not isinstance(transactions, list):
        raise ValueError("Case 'transactions' must be a list")

    state = copy.deepcopy(case["initial_state"])
    results = []
    committed_count = 0
    rolled_back_count = 0

    for idx, tx in enumerate(transactions):
        if not isinstance(tx, dict) or "patch" not in tx:
            raise ValueError(
                "Invalid transaction at index %d: expected an object with a "
                "'patch' member" % idx
            )
        tx_id = tx.get("id") or ("tx-%d" % idx)
        mode = tx.get("mode")
        # Snapshot before the transaction so a failed multi-step patch can be
        # restored to its exact pre-transaction state.
        snapshot = copy.deepcopy(state)

        if mode == "json_patch":
            try:
                state = apply_json_patch(state, tx["patch"])
            except PatchError as exc:
                state = snapshot
                rolled_back_count += 1
                results.append(
                    _result_record(
                        tx_id, mode, False, exc.step, str(exc), state
                    )
                )
                continue
            committed_count += 1
            results.append(_result_record(tx_id, mode, True, None, None, state))

        elif mode == "merge_patch":
            # RFC 7396 merge is total over JSON values and commits directly.
            state = apply_merge_patch(state, tx["patch"])
            committed_count += 1
            results.append(_result_record(tx_id, mode, True, None, None, state))

        else:
            raise ValueError(
                "Unsupported transaction mode: %r (expected 'json_patch' or "
                "'merge_patch')" % (mode,)
            )

    return {
        "name": case.get("name") or "unnamed",
        "valid": True,
        "error": None,
        "committed_count": committed_count,
        "rolled_back_count": rolled_back_count,
        "results": results,
        "final_state": state,
        "final_sha256_prefix": state_fingerprint(state),
    }

