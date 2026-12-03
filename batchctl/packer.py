"""Basic JSONL batch packer prototype."""
import json

DEFAULT_ALLOWED_URLS = ("/v1/chat/completions", "/v1/embeddings")


class BatchError(ValueError):
    """Raised on invalid batch configuration or input schema."""


def validate_record(raw_line, line_no, allowed_urls=DEFAULT_ALLOWED_URLS):
    try:
        obj = json.loads(raw_line)
    except Exception as exc:
        return None, {"line": line_no, "custom_id": None, "code": "invalid_json", "message": str(exc)}
    if not isinstance(obj, dict) or not obj.get("custom_id"):
        return None, {"line": line_no, "custom_id": None, "code": "not_object", "message": "object with custom_id required"}
    return obj, None


def pack_batch(jsonl_source, *, mode="strict", max_shard_bytes=65536, max_requests_per_shard=50000,
               allowed_urls=None, completed_ids=None):
    lines = jsonl_source.splitlines() if isinstance(jsonl_source, str) else list(jsonl_source)
    urls = list(allowed_urls) if allowed_urls else list(DEFAULT_ALLOWED_URLS)
    records, errors = [], []
    for idx, line in enumerate(lines, 1):
        rec, err = validate_record(line, idx, urls)
        if err:
            errors.append(err)
        else:
            records.append(rec)
    shards, cur_lines, cur_ids, cur_size = [], [], [], 0
    for rec in records:
        enc = json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"
        sz = len(enc)
        if cur_lines and cur_size + sz > max_shard_bytes:
            shards.append({"shard_index": len(shards), "request_count": len(cur_ids), "byte_size": cur_size,
                           "custom_ids": cur_ids, "jsonl": "".join(cur_lines)})
            cur_lines, cur_ids, cur_size = [], [], 0
        cur_lines.append(enc)
        cur_ids.append(rec["custom_id"])
        cur_size += sz
    if cur_lines:
        shards.append({"shard_index": len(shards), "request_count": len(cur_ids), "byte_size": cur_size,
                       "custom_ids": cur_ids, "jsonl": "".join(cur_lines)})
    total_bytes = sum(s["byte_size"] for s in shards)
    return {
        "op": "pack", "mode": mode, "status": "ok" if not errors else "failed",
        "shards": shards if not errors else [], "skipped_completed_ids": [],
        "errors": errors, "quarantined": [],
        "summary": {
            "total_lines": len(lines), "valid_records": len(records),
            "packed_records": len(records) if not errors else 0, "skipped_completed": 0,
            "error_count": len(errors), "shard_count": len(shards) if not errors else 0,
            "total_bytes": total_bytes if not errors else 0,
        },
    }
