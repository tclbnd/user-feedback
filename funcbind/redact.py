"""Audit redaction utilities for tool-call arguments.

The redactor understands dotted paths with ``*`` wildcards over list
indices / dict keys, two masking modes (``mask`` and ``keep_last``), and
never mutates the payload it is given: redaction always runs on a deep
copy.
"""
import copy

DEFAULT_MASK = "***"
DEFAULT_KEEP_LAST = 4
VALID_MODES = ("mask", "keep_last")


class RedactRuleError(ValueError):
    """Raised when a redaction rule is malformed."""


def normalize_rule(entry):
    """Validate one ``redact_paths`` entry and return a normalized rule."""
    if isinstance(entry, str):
        rule = {"path": entry, "mode": "mask", "keep_last": DEFAULT_KEEP_LAST, "mask": DEFAULT_MASK}
    elif isinstance(entry, dict):
        path = entry.get("path")
        if not isinstance(path, str) or not path:
            raise RedactRuleError("redaction rule requires a non-empty string 'path'")
        mode = entry.get("mode", "mask")
        if mode not in VALID_MODES:
            raise RedactRuleError(
                f"invalid redaction mode {mode!r}; expected one of {VALID_MODES}"
            )
        mask = entry.get("mask", DEFAULT_MASK)
        if not isinstance(mask, str):
            raise RedactRuleError("redaction 'mask' must be a string")
        keep_last = entry.get("keep_last", DEFAULT_KEEP_LAST)
        if isinstance(keep_last, bool) or not isinstance(keep_last, int) or keep_last < 0:
            raise RedactRuleError("redaction 'keep_last' must be a non-negative integer")
        rule = {"path": path, "mode": mode, "keep_last": keep_last, "mask": mask}
    else:
        raise RedactRuleError("redact_paths entries must be strings or objects")

    segments = rule["path"].split(".")
    if any(seg == "" for seg in segments):
        raise RedactRuleError(f"invalid redaction path {rule['path']!r}: empty path segment")
    rule["segments"] = segments
    return rule


def validate_redact_paths(rules):
    """Validate a full ``redact_paths`` list; returns normalized rules."""
    if rules is None:
        return []
    if not isinstance(rules, list):
        raise RedactRuleError("tool.redact_paths must be a list")
    return [normalize_rule(entry) for entry in rules]


def _redact_value(value, rule):
    """Return the replacement for a targeted non-null value."""
    mask = rule["mask"]
    if rule["mode"] == "keep_last":
        keep_last = rule["keep_last"]
        # Only strings strictly longer than keep_last (with keep_last > 0)
        # keep their tail; everything else (short strings, keep_last == 0,
        # non-strings) is fully masked so short secrets never leak.
        if isinstance(value, str) and keep_last > 0 and len(value) > keep_last:
            return mask + value[-keep_last:]
    return mask


def _expand_targets(node, segments, pos, concrete, targets):
    """Expand a path pattern against ``node``.

    Appends ``(concrete_path, parent_container, key)`` tuples for every
    concrete leaf target.  Missing paths and type-mismatched intermediates
    are skipped silently.
    """
    segment = segments[pos]
    last = pos == len(segments) - 1

    if segment == "*":
        if isinstance(node, dict):
            children = [(key, node[key]) for key in node]
        elif isinstance(node, list):
            children = [(index, node[index]) for index in range(len(node))]
        else:
            return
    elif isinstance(node, dict):
        if segment not in node:
            return
        children = [(segment, node[segment])]
    elif isinstance(node, list):
        # Literal numeric segments index lists (e.g. ``headers.0...``).
        if not segment.isdigit():
            return
        index = int(segment)
        if index >= len(node):
            return
        children = [(index, node[index])]
    else:
        return

    for key, child in children:
        parts = concrete + [str(key)]
        if last:
            targets.append((".".join(parts), node, key))
        else:
            _expand_targets(child, segments, pos + 1, parts, targets)


def redact_payload(payload, redact_paths):
    """Return ``(audited_copy, redacted_concrete_paths)``.

    ``payload`` is never mutated.  Rules run in declaration order; a
    concrete path already modified by an earlier rule is not overwritten.
    Targets whose current value is ``None`` are left as ``null`` and are
    not reported.  The returned path list is sorted lexicographically.
    """
    if not isinstance(payload, dict):
        return payload, []

    audit = copy.deepcopy(payload)
    done = set()
    redacted = set()

    for raw_rule in redact_paths or []:
        rule = normalize_rule(raw_rule)
        targets = []
        _expand_targets(audit, rule["segments"], 0, [], targets)
        for concrete_path, parent, key in targets:
            if concrete_path in done:
                continue
            value = parent[key]
            if value is None:
                # Nulls stay null and are not counted as redacted.
                continue
            parent[key] = _redact_value(value, rule)
            done.add(concrete_path)
            redacted.add(concrete_path)

    return audit, sorted(redacted)
