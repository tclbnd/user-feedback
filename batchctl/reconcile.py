"""Basic result reconciliation prototype."""
import json

from .packer import BatchError, pack_batch


def reconcile_results(input_ids, response_files, error_files=None):
    by_id = {}
    for content in response_files:
        for line in content.splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            by_id[obj["custom_id"]] = obj
    ordered, retry_ids, missing_ids = [], [], []
    pt = ct = tt = succ = 0
    for cid in input_ids:
        rec = by_id.get(cid)
        if rec is None:
            missing_ids.append(cid)
            retry_ids.append(cid)
            ordered.append({"custom_id": cid, "status": "missing", "status_code": None, "error_code": None, "usage": None})
            continue
        resp = rec.get("response") or {}
        sc = resp.get("status_code", 200)
        u = (resp.get("body") or {}).get("usage") or {}
        usage = {"prompt_tokens": u.get("prompt_tokens", 0), "completion_tokens": u.get("completion_tokens", 0),
                 "total_tokens": u.get("total_tokens", 0)}
        pt += usage["prompt_tokens"]
        ct += usage["completion_tokens"]
        tt += usage["total_tokens"]
        succ += 1
        ordered.append({"custom_id": cid, "status": "succeeded", "status_code": sc, "error_code": None, "usage": usage})
    return {
        "op": "reconcile", "ordered_records": ordered, "retry_ids": retry_ids,
        "missing_ids": missing_ids, "duplicate_ids": [], "orphan_ids": [], "malformed_lines": [],
        "summary": {
            "total_input": len(input_ids), "succeeded": succ, "http_failed": 0, "batch_errored": 0,
            "missing": len(missing_ids), "duplicates": 0, "orphans": 0, "malformed_lines": 0,
            "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": tt},
        },
    }


def run_workflow(jsonl_source, response_files, error_files=None, **kwargs):
    init_pack = pack_batch(jsonl_source, **kwargs)
    ids = [cid for s in init_pack["shards"] for cid in s["custom_ids"]]
    rec = reconcile_results(ids, response_files, error_files)
    return {"op": "workflow", "initial_pack": init_pack, "reconcile": rec, "retry_pack": pack_batch([], **kwargs)}


def evaluate_case(case, default_name="case"):
    if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
        return {"name": default_name, "valid": False, "error": "invalid case object", "results": []}
    name, results = case.get("name") or default_name, []
    try:
        for op_obj in case["operations"]:
            op = op_obj.get("op")
            if op == "pack":
                src = op_obj["jsonl"] if "jsonl" in op_obj else op_obj["jsonl_lines"]
                results.append(pack_batch(
                    src, mode=op_obj.get("mode", "strict"),
                    max_shard_bytes=op_obj.get("max_shard_bytes", 65536),
                    max_requests_per_shard=op_obj.get("max_requests_per_shard", 50000),
                    allowed_urls=op_obj.get("allowed_urls"), completed_ids=op_obj.get("completed_ids"),
                ))
            elif op == "reconcile":
                results.append(reconcile_results(op_obj["input_ids"], op_obj["response_files"], op_obj.get("error_files")))
            elif op == "workflow":
                src = op_obj["jsonl"] if "jsonl" in op_obj else op_obj["jsonl_lines"]
                results.append(run_workflow(
                    src, op_obj["response_files"], op_obj.get("error_files"),
                    mode=op_obj.get("mode", "strict"),
                    max_shard_bytes=op_obj.get("max_shard_bytes", 65536),
                    max_requests_per_shard=op_obj.get("max_requests_per_shard", 50000),
                    allowed_urls=op_obj.get("allowed_urls"),
                ))
            else:
                raise BatchError(f"unknown op: {op}")
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
    return {"name": name, "valid": True, "error": None, "results": results}
