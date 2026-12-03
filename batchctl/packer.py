"""Offline batch JSONL validator and UTF-8 byte/count shard packer.

Zero third-party dependencies: only the Python standard library is used.
"""
import json
import re

DEFAULT_ALLOWED_URLS = ("/v1/chat/completions", "/v1/embeddings")
DEFAULT_MODE = "strict"
DEFAULT_MAX_SHARD_BYTES = 65536
DEFAULT_MAX_REQUESTS_PER_SHARD = 50000

# Printable, non-whitespace ASCII (0x21..0x7e), 1..64 characters.
_CUSTOM_ID_RE = re.compile(r"^[\x21-\x7e]{1,64}$")
_CHAT_ROLES = frozenset(("system", "user", "assistant", "tool"))
_UNSET = object()


class BatchError(ValueError):
    """Raised on invalid batch configuration or input schema."""


def _is_strict_positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def validate_pack_config(mode, max_shard_bytes, max_requests_per_shard,
                         allowed_urls, completed_ids):
    """Validate packer configuration, raising :class:`BatchError` on failure."""
    if mode not in ("strict", "quarantine"):
        raise BatchError("invalid mode %r: expected 'strict' or 'quarantine'" % (mode,))
    if not _is_strict_positive_int(max_shard_bytes):
        raise BatchError("max_shard_bytes must be a positive non-boolean integer")
    if not _is_strict_positive_int(max_requests_per_shard):
        raise BatchError("max_requests_per_shard must be a positive non-boolean integer")
    if not isinstance(allowed_urls, (list, tuple)) or isinstance(allowed_urls, str) or not allowed_urls:
        raise BatchError("allowed_urls must be a non-empty list of URL strings")
    for url in allowed_urls:
        if not isinstance(url, str) or not url.startswith("/"):
            raise BatchError("every allowed_url must be a string starting with '/'")
    if not isinstance(completed_ids, (list, tuple)) or isinstance(completed_ids, str):
        raise BatchError("completed_ids must be a list of strings")
    for cid in completed_ids:
        if not isinstance(cid, str):
            raise BatchError("completed_ids must be a list of strings")


def _validate_chat_body(body):
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        return False
    for message in messages:
        if not isinstance(message, dict):
            return False
        if message.get("role") not in _CHAT_ROLES:
            return False
        if "content" not in message:
            return False
        content = message["content"]
        if content is None:
            tool_calls = message.get("tool_calls")
            if not (message.get("role") == "assistant"
                    and isinstance(tool_calls, list) and tool_calls):
                return False
        elif not isinstance(content, (str, list)):
            return False
    max_tokens = body.get("max_tokens", _UNSET)
    if max_tokens is not _UNSET and max_tokens is not None:
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
            return False
    return True


def _validate_embeddings_body(body):
    value = body.get("input")
    if isinstance(value, str):
        return len(value) > 0
    if isinstance(value, list) and value:
        if all(isinstance(item, str) and item for item in value):
            return True
        if all(isinstance(item, int) and not isinstance(item, bool) for item in value):
            return True
    return False


_ENDPOINT_BODY_VALIDATORS = {
    "/v1/chat/completions": _validate_chat_body,
    "/v1/embeddings": _validate_embeddings_body,
}


def validate_record(raw_line, line_no, allowed_urls=DEFAULT_ALLOWED_URLS):
    """Validate one JSONL request line.

    Returns ``(obj, None)`` when the line is a structurally valid request,
    otherwise ``(None, error_entry)`` where the error entry follows the
    ``{"line", "custom_id", "code", "message"}`` schema.
    """
    try:
        obj = json.loads(raw_line)
    except Exception as exc:
        return None, {"line": line_no, "custom_id": None,
                      "code": "invalid_json", "message": "invalid JSON: " + str(exc)}
    if not isinstance(obj, dict):
        return None, {"line": line_no, "custom_id": None,
                      "code": "not_object",
                      "message": "top-level JSON value must be an object"}

    raw_cid = obj.get("custom_id")
    cid_for_error = raw_cid if isinstance(raw_cid, str) else None
    if not isinstance(raw_cid, str) or not _CUSTOM_ID_RE.match(raw_cid):
        return None, {"line": line_no, "custom_id": cid_for_error,
                      "code": "invalid_custom_id",
                      "message": "custom_id must be 1..64 printable non-whitespace ASCII characters"}

    if obj.get("method") != "POST":
        return None, {"line": line_no, "custom_id": raw_cid,
                      "code": "invalid_method", "message": "method must be exactly 'POST'"}

    url = obj.get("url")
    if not isinstance(url, str) or url not in allowed_urls:
        return None, {"line": line_no, "custom_id": raw_cid,
                      "code": "disallowed_url",
                      "message": "url " + repr(url) + " is not in the endpoint allow-list"}

    body = obj.get("body")
    model = body.get("model") if isinstance(body, dict) else None
    if not isinstance(model, str) or not model.strip():
        return None, {"line": line_no, "custom_id": raw_cid,
                      "code": "invalid_body",
                      "message": "body must be an object with a non-empty string 'model'"}

    validator = _ENDPOINT_BODY_VALIDATORS.get(url)
    if validator is None or not validator(body):
        return None, {"line": line_no, "custom_id": raw_cid,
                      "code": "invalid_endpoint_body",
                      "message": "body fails endpoint requirements for " + repr(url)}

    return obj, None


def _emit_error(mode, entry, errors, quarantined):
    if mode == "strict":
        errors.append(entry)
    else:
        quarantined.append(entry)


def _build_shard(shard_index, ids, encoded_lines, byte_size):
    return {
        "shard_index": shard_index,
        "request_count": len(ids),
        "byte_size": byte_size,
        "custom_ids": ids,
        "jsonl": "".join(encoded_lines),
    }


def pack_batch(jsonl_source, *, mode=DEFAULT_MODE,
               max_shard_bytes=DEFAULT_MAX_SHARD_BYTES,
               max_requests_per_shard=DEFAULT_MAX_REQUESTS_PER_SHARD,
               allowed_urls=None, completed_ids=None):
    """Validate ``jsonl_source`` and pack valid requests into ordered shards."""
    urls = DEFAULT_ALLOWED_URLS if allowed_urls is None else allowed_urls
    completed = () if completed_ids is None else completed_ids
    # Validate the raw caller-supplied values first so strings are rejected
    # rather than silently coerced into character lists.
    validate_pack_config(mode, max_shard_bytes, max_requests_per_shard, urls, completed)
    urls = list(urls)
    completed = list(completed)
    completed_set = set(completed)

    if isinstance(jsonl_source, str):
        lines = jsonl_source.splitlines()
    elif isinstance(jsonl_source, (list, tuple)):
        lines = list(jsonl_source)
        for line in lines:
            if not isinstance(line, str):
                raise BatchError("jsonl_lines must be a list of strings")
    else:
        raise BatchError("jsonl source must be a string or a list of strings")

    errors = []
    quarantined = []
    skipped_completed_ids = []
    seen_custom_ids = set()
    valid_records = 0
    candidates = []  # (custom_id, canonical_encoded_line, utf8_byte_size)

    for line_no, raw_line in enumerate(lines, 1):
        obj, error = validate_record(raw_line, line_no, urls)
        if error is not None:
            _emit_error(mode, error, errors, quarantined)
            continue

        custom_id = obj["custom_id"]
        if custom_id in seen_custom_ids:
            _emit_error(mode, {
                "line": line_no, "custom_id": custom_id,
                "code": "duplicate_custom_id",
                "message": "custom_id " + repr(custom_id) + " appears more than once",
            }, errors, quarantined)
            continue
        seen_custom_ids.add(custom_id)
        valid_records += 1

        # Incremental resume: completed records consume no shard quota and are
        # exempt from the single-record byte cap.
        if custom_id in completed_set:
            skipped_completed_ids.append(custom_id)
            continue

        encoded = json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"
        record_bytes = len(encoded.encode("utf-8"))
        if record_bytes > max_shard_bytes:
            _emit_error(mode, {
                "line": line_no, "custom_id": custom_id,
                "code": "record_exceeds_max_bytes",
                "message": ("record is " + str(record_bytes) + " UTF-8 bytes, exceeding the "
                            + str(max_shard_bytes) + "-byte shard limit; refusing to truncate"),
            }, errors, quarantined)
            continue
        candidates.append((custom_id, encoded, record_bytes))

    error_count = len(errors) + len(quarantined)

    if mode == "strict" and errors:
        return {
            "op": "pack", "mode": mode, "status": "failed",
            "shards": [], "skipped_completed_ids": skipped_completed_ids,
            "errors": errors, "quarantined": [],
            "summary": {
                "total_lines": len(lines),
                "valid_records": valid_records,
                "packed_records": 0,
                "skipped_completed": len(skipped_completed_ids),
                "error_count": error_count,
                "shard_count": 0,
                "total_bytes": 0,
            },
        }

    shards = []
    current_ids = []
    current_lines = []
    current_bytes = 0
    for custom_id, encoded, record_bytes in candidates:
        if current_lines and (
            len(current_ids) >= max_requests_per_shard
            or current_bytes + record_bytes > max_shard_bytes
        ):
            shards.append(_build_shard(len(shards), current_ids, current_lines, current_bytes))
            current_ids, current_lines, current_bytes = [], [], 0
        current_ids.append(custom_id)
        current_lines.append(encoded)
        current_bytes += record_bytes
    if current_lines:
        shards.append(_build_shard(len(shards), current_ids, current_lines, current_bytes))

    total_bytes = sum(shard["byte_size"] for shard in shards)
    packed_records = sum(shard["request_count"] for shard in shards)
    status = "partial" if quarantined else "ok"

    return {
        "op": "pack", "mode": mode, "status": status,
        "shards": shards,
        "skipped_completed_ids": skipped_completed_ids,
        "errors": errors,
        "quarantined": quarantined,
        "summary": {
            "total_lines": len(lines),
            "valid_records": valid_records,
            "packed_records": packed_records,
            "skipped_completed": len(skipped_completed_ids),
            "error_count": error_count,
            "shard_count": len(shards),
            "total_bytes": total_bytes,
        },
    }
