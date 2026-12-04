"""Basic chunked stub and case evaluator prototype."""
import base64

from .parser import HTTPGuardError, parse_http1_pipeline, parse_http1_request

FORBIDDEN_TRAILERS = frozenset({
    "host",
    "content-length",
    "transfer-encoding",
    "authorization",
    "te",
    "trailer",
    "cache-control",
    "expect",
})


def decode_chunked_body(data, pos=0, max_body_bytes=65536):
    raise HTTPGuardError(400, "chunked transfer decoding not implemented")


def _extract_bytes(op_obj):
    if ("raw" in op_obj) == ("raw_b64" in op_obj):
        raise ValueError("provide exactly one of raw or raw_b64")
    if "raw" in op_obj and isinstance(op_obj["raw"], str):
        return op_obj["raw"].encode("utf-8")
    if "raw_b64" in op_obj and isinstance(op_obj["raw_b64"], str):
        return base64.b64decode(op_obj["raw_b64"])
    raise ValueError("raw or raw_b64 str required")


def evaluate_case(case, default_name="case"):
    if not isinstance(case, dict) or not isinstance(case.get("operations"), list) or not case["operations"]:
        return {"name": case.get("name", default_name) if isinstance(case, dict) else default_name, "valid": False, "error": "invalid case", "results": []}
    name, results = case.get("name") or default_name, []
    try:
        for op_obj in case["operations"]:
            op = op_obj["op"]
            raw = _extract_bytes(op_obj)
            limit = op_obj.get("max_body_bytes", 65536)
            if op == "inspect":
                res = parse_http1_request(raw, max_body_bytes=limit)
                results.append({"op": "inspect", **res})
            elif op == "pipeline":
                res = parse_http1_pipeline(raw, max_body_bytes=limit)
                results.append({"op": "pipeline", **res})
            else:
                raise ValueError(f"unknown op: {op}")
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
    return {"name": name, "valid": True, "error": None, "results": results}
