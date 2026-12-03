"""Out-of-order batch result reconciliation, resume workflow, and case runner."""
import json

from .packer import BatchError, pack_batch

_MISSING_RECORD_TEMPLATE = {
    "status": "missing",
    "status_code": None,
    "error_code": None,
    "usage": None,
}


def _validate_string_list(value, field):
    if not isinstance(value, list):
        raise BatchError(field + " must be a list of strings")
    for item in value:
        if not isinstance(item, str):
            raise BatchError(field + " must be a list of strings")
    return value


def _is_strict_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _extract_usage(body):
    usage = body.get("usage") if isinstance(body, dict) else None
    if not isinstance(usage, dict):
        usage = {}

    def token(name):
        value = usage.get(name)
        return value if _is_strict_int(value) and value >= 0 else 0

    prompt_tokens = token("prompt_tokens")
    completion_tokens = token("completion_tokens")
    total_value = usage.get("total_tokens")
    if _is_strict_int(total_value) and total_value >= 0:
        total_tokens = total_value
    else:
        total_tokens = prompt_tokens + completion_tokens
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }


def _parse_receipt(obj):
    """Classify a well-formed receipt object into an ordered record payload."""
    error = obj.get("error")
    response = obj.get("response")
    if error is not None or response is None:
        error_code = "batch_error"
        if isinstance(error, dict) and isinstance(error.get("code"), str) and error["code"]:
            error_code = error["code"]
        return {
            "status": "batch_error",
            "status_code": None,
            "error_code": error_code,
            "usage": None,
        }

    status_code = response.get("status_code")
    if not _is_strict_int(status_code):
        return None
    body = response.get("body")
    if 200 <= status_code < 300:
        return {
            "status": "succeeded",
            "status_code": status_code,
            "error_code": None,
            "usage": _extract_usage(body if isinstance(body, dict) else {}),
        }

    error_code = "http_" + str(status_code)
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        body_error = body["error"]
        candidate = body_error.get("code") or body_error.get("type")
        if isinstance(candidate, str) and candidate:
            error_code = candidate
    return {
        "status": "http_error",
        "status_code": status_code,
        "error_code": error_code,
        "usage": None,
    }


def reconcile_results(input_ids, response_files, error_files=None):
    """Reconcile out-of-order response/error receipts back to ``input_ids``."""
    _validate_string_list(input_ids, "input_ids")
    if not input_ids:
        raise BatchError("input_ids must not be empty")
    if len(set(input_ids)) != len(input_ids):
        raise BatchError("input_ids must not contain duplicates")
    _validate_string_list(response_files, "response_files")
    error_files = [] if error_files is None else error_files
    _validate_string_list(error_files, "error_files")

    input_set = set(input_ids)
    receipts = {}  # custom_id -> classified record payload (first-wins)
    seen_custom_ids = set()
    duplicate_ids = []
    orphan_ids = []
    malformed_lines = []

    def scan(content, source, file_index):
        for line_no, line in enumerate(content.splitlines(), 1):
            try:
                obj = json.loads(line)
            except Exception as exc:
                malformed_lines.append({
                    "source": source, "file_index": file_index, "line": line_no,
                    "message": "invalid JSON: " + str(exc),
                })
                continue
            if not isinstance(obj, dict):
                malformed_lines.append({
                    "source": source, "file_index": file_index, "line": line_no,
                    "message": "receipt must be a JSON object",
                })
                continue
            custom_id = obj.get("custom_id")
            if not isinstance(custom_id, str) or not custom_id:
                malformed_lines.append({
                    "source": source, "file_index": file_index, "line": line_no,
                    "message": "receipt is missing a non-empty string custom_id",
                })
                continue
            payload = _parse_receipt(obj)
            if payload is None:
                malformed_lines.append({
                    "source": source, "file_index": file_index, "line": line_no,
                    "message": "receipt needs a valid response with strict-int status_code",
                })
                continue
            if custom_id not in input_set:
                if custom_id not in seen_custom_ids:
                    orphan_ids.append(custom_id)
                elif custom_id not in duplicate_ids:
                    duplicate_ids.append(custom_id)
                seen_custom_ids.add(custom_id)
                continue
            if custom_id in seen_custom_ids:
                if custom_id not in duplicate_ids:
                    duplicate_ids.append(custom_id)
                continue
            seen_custom_ids.add(custom_id)
            receipts[custom_id] = payload

    for index, content in enumerate(response_files):
        scan(content, "response", index)
    for index, content in enumerate(error_files):
        scan(content, "error", index)

    ordered_records = []
    retry_ids = []
    missing_ids = []
    prompt_total = completion_total = total_tokens = 0
    succeeded = http_failed = batch_errored = 0

    for custom_id in input_ids:
        payload = receipts.get(custom_id)
        if payload is None:
            missing_ids.append(custom_id)
            retry_ids.append(custom_id)
            record = {"custom_id": custom_id}
            record.update(_MISSING_RECORD_TEMPLATE)
            ordered_records.append(record)
            continue
        record = {"custom_id": custom_id}
        record.update(payload)
        ordered_records.append(record)
        status = payload["status"]
        if status == "succeeded":
            succeeded += 1
            usage = payload["usage"]
            prompt_total += usage["prompt_tokens"]
            completion_total += usage["completion_tokens"]
            total_tokens += usage["total_tokens"]
        else:
            retry_ids.append(custom_id)
            if status == "http_error":
                http_failed += 1
            elif status == "batch_error":
                batch_errored += 1

    return {
        "op": "reconcile",
        "ordered_records": ordered_records,
        "retry_ids": retry_ids,
        "missing_ids": missing_ids,
        "duplicate_ids": duplicate_ids,
        "orphan_ids": orphan_ids,
        "malformed_lines": malformed_lines,
        "summary": {
            "total_input": len(input_ids),
            "succeeded": succeeded,
            "http_failed": http_failed,
            "batch_errored": batch_errored,
            "missing": len(missing_ids),
            "duplicates": len(duplicate_ids),
            "orphans": len(orphan_ids),
            "malformed_lines": len(malformed_lines),
            "usage": {
                "prompt_tokens": prompt_total,
                "completion_tokens": completion_total,
                "total_tokens": total_tokens,
            },
        },
    }


def run_workflow(jsonl_source, response_files, error_files=None, **kwargs):
    """Pack, reconcile the packed IDs, then repack only the failed/missing IDs."""
    initial_pack = pack_batch(jsonl_source, **kwargs)
    if initial_pack["status"] == "failed":
        return {
            "op": "workflow",
            "initial_pack": initial_pack,
            "reconcile": None,
            "retry_pack": None,
        }

    packed_ids = [custom_id for shard in initial_pack["shards"]
                  for custom_id in shard["custom_ids"]]
    reconcile = reconcile_results(packed_ids, response_files, error_files)

    succeeded_ids = [
        record["custom_id"]
        for record in reconcile["ordered_records"]
        if record["status"] == "succeeded"
    ]
    retry_kwargs = dict(kwargs)
    retry_kwargs["completed_ids"] = succeeded_ids
    retry_pack = pack_batch(jsonl_source, **retry_kwargs)

    return {
        "op": "workflow",
        "initial_pack": initial_pack,
        "reconcile": reconcile,
        "retry_pack": retry_pack,
    }


def _require_mapping(obj, field):
    if not isinstance(obj, dict):
        raise BatchError(field + " must be an object")


def _validate_source_fields(op_obj):
    has_jsonl = "jsonl" in op_obj
    has_lines = "jsonl_lines" in op_obj
    if has_jsonl == has_lines:
        raise BatchError("exactly one of 'jsonl' or 'jsonl_lines' must be provided")
    if has_jsonl and not isinstance(op_obj["jsonl"], str):
        raise BatchError("'jsonl' must be a string")
    if has_lines:
        lines = op_obj["jsonl_lines"]
        if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
            raise BatchError("'jsonl_lines' must be a list of strings")


def _validate_limit_fields(op_obj):
    for field in ("max_shard_bytes", "max_requests_per_shard"):
        if field in op_obj:
            value = op_obj[field]
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise BatchError(field + " must be a positive non-boolean integer")


def _validate_allowed_urls_field(op_obj):
    if "allowed_urls" in op_obj:
        urls = op_obj["allowed_urls"]
        if not isinstance(urls, list) or not urls:
            raise BatchError("allowed_urls must be a non-empty list of URL strings")
        for url in urls:
            if not isinstance(url, str) or not url.startswith("/"):
                raise BatchError("every allowed_url must be a string starting with '/'")


def _validate_pack_operation(op_obj):
    _validate_source_fields(op_obj)
    mode = op_obj.get("mode", "strict")
    if mode not in ("strict", "quarantine"):
        raise BatchError("invalid mode " + repr(mode) + ": expected 'strict' or 'quarantine'")
    _validate_limit_fields(op_obj)
    _validate_allowed_urls_field(op_obj)
    if "completed_ids" in op_obj:
        _validate_string_list(op_obj["completed_ids"], "completed_ids")


def _pack_kwargs(op_obj):
    kwargs = {}
    for field in ("mode", "max_shard_bytes", "max_requests_per_shard",
                  "allowed_urls", "completed_ids"):
        if field in op_obj:
            kwargs[field] = op_obj[field]
    return kwargs


def _validate_reconcile_operation(op_obj):
    input_ids = op_obj.get("input_ids")
    _validate_string_list(input_ids, "input_ids")
    if not input_ids:
        raise BatchError("input_ids must not be empty")
    if len(set(input_ids)) != len(input_ids):
        raise BatchError("input_ids must not contain duplicates")
    _validate_string_list(op_obj.get("response_files"), "response_files")
    if "error_files" in op_obj:
        _validate_string_list(op_obj.get("error_files"), "error_files")


def _validate_workflow_operation(op_obj):
    _validate_source_fields(op_obj)
    if "mode" in op_obj and op_obj["mode"] not in ("strict", "quarantine"):
        raise BatchError("invalid mode " + repr(op_obj["mode"]))
    _validate_limit_fields(op_obj)
    _validate_allowed_urls_field(op_obj)
    _validate_string_list(op_obj.get("response_files"), "response_files")
    if "error_files" in op_obj:
        _validate_string_list(op_obj.get("error_files"), "error_files")


def evaluate_case(case, default_name="case"):
    """Validate a case descriptor and execute its operations in order."""
    if not isinstance(case, dict):
        return {"name": default_name, "valid": False,
                "error": "case must be a JSON object", "results": []}
    operations = case.get("operations")
    if not isinstance(operations, list):
        return {"name": default_name, "valid": False,
                "error": "case requires an 'operations' list", "results": []}
    name = case.get("name")
    if name is None:
        name = default_name
    elif not isinstance(name, str):
        return {"name": default_name, "valid": False,
                "error": "case 'name' must be a string", "results": []}

    results = []
    try:
        for op_obj in operations:
            _require_mapping(op_obj, "operation")
            op = op_obj.get("op")
            if op == "pack":
                _validate_pack_operation(op_obj)
                source = op_obj["jsonl"] if "jsonl" in op_obj else op_obj["jsonl_lines"]
                results.append(pack_batch(source, **_pack_kwargs(op_obj)))
            elif op == "reconcile":
                _validate_reconcile_operation(op_obj)
                results.append(reconcile_results(
                    op_obj["input_ids"],
                    op_obj["response_files"],
                    op_obj.get("error_files"),
                ))
            elif op == "workflow":
                _validate_workflow_operation(op_obj)
                source = op_obj["jsonl"] if "jsonl" in op_obj else op_obj["jsonl_lines"]
                workflow_kwargs = {}
                for field in ("mode", "max_shard_bytes", "max_requests_per_shard",
                              "allowed_urls"):
                    if field in op_obj:
                        workflow_kwargs[field] = op_obj[field]
                results.append(run_workflow(
                    source,
                    op_obj["response_files"],
                    op_obj.get("error_files"),
                    **workflow_kwargs,
                ))
            else:
                raise BatchError("unknown op: " + repr(op))
    except BatchError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
    except Exception as exc:  # defensive: never leak a traceback through the CLI
        return {"name": name, "valid": False,
                "error": exc.__class__.__name__ + ": " + str(exc), "results": []}

    return {"name": name, "valid": True, "error": None, "results": results}
