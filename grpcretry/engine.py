"""Simulate gRPC client calls against scripted server responses."""

STATUS = ("OK", "CANCELLED", "UNKNOWN", "INVALID_ARGUMENT", "DEADLINE_EXCEEDED", "NOT_FOUND",
          "ALREADY_EXISTS", "PERMISSION_DENIED", "RESOURCE_EXHAUSTED", "FAILED_PRECONDITION", "ABORTED",
          "OUT_OF_RANGE", "UNIMPLEMENTED", "INTERNAL", "UNAVAILABLE", "DATA_LOSS", "UNAUTHENTICATED")


class RetryConfigError(ValueError):
    """Input document does not follow the case schema."""


def parse_duration(value, field="duration"):
    if not isinstance(value, str) or not value.endswith("s"):
        raise RetryConfigError(f"{field} must be a duration string such as '0.25s'")
    return int(float(value[:-1]) * 1000)


def parse_status(value, field="status"):
    if value not in STATUS:
        raise RetryConfigError(f"{field}: unknown status code {value!r}")
    return value


def load_policy(cfg):
    retry = cfg.get("retryPolicy")
    if not retry:
        return None
    return {"max": retry["maxAttempts"], "delay": parse_duration(retry["initialBackoff"], "initialBackoff"),
            "codes": {parse_status(c, "retryableStatusCodes") for c in retry["retryableStatusCodes"]}}


def simulate_rpc(spec, policy):
    at = spec["start"]
    attempts = []
    for n, resp in enumerate(spec["attempts"], 1):
        status = parse_status(resp["status"])
        end = at + resp["latency"]
        attempts.append({"n": n, "start": at, "end": end, "outcome": status, "tokens": None})
        if status == "OK":
            reason = "SUCCESS"
            break
        if policy is None or status not in policy["codes"]:
            reason = "FATAL_STATUS"
            break
        if n >= policy["max"]:
            reason = "ATTEMPTS_EXHAUSTED"
            break
        at = end + policy["delay"]
    else:
        raise RetryConfigError(f"rpc {spec['id']} has no scripted response for attempt {len(attempts) + 1}")
    return {"id": spec["id"], "policy": "retry" if policy else "none", "status": status, "reason": reason,
            "committed": n, "end": end, "attempts": attempts}


def evaluate_case(case):
    if not isinstance(case, dict) or not case.get("name") or not case.get("rpcs"):
        raise RetryConfigError("case needs a non-empty name and rpcs")
    policy = load_policy(case.get("config") or {})
    rpcs = [simulate_rpc(spec, policy) for spec in case["rpcs"]]
    return {"name": case["name"], "valid": True, "error": None, "rpcs": rpcs, "tokens": None}
