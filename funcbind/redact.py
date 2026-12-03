"""Audit redaction utilities for tool-call arguments."""


def redact_payload(payload, redact_paths):
    """Return a shallow redacted copy of payload along with modified keys."""
    if not isinstance(payload, dict):
        return payload, []
    audit = dict(payload)
    redacted = []
    for entry in redact_paths or []:
        if isinstance(entry, str):
            path, mask = entry, "***"
        elif isinstance(entry, dict):
            path = entry.get("path", "")
            mask = entry.get("mask", "***")
        else:
            continue
        if path in audit and audit[path] is not None:
            audit[path] = mask
            if path not in redacted:
                redacted.append(path)
    redacted.sort()
    return audit, redacted
