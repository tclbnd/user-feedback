"""Simulate gRPC client calls against scripted server responses.

The simulation follows the client-side behavior described in gRFC A6
(Retry Policy, Hedging Policy, Retry Throttling and Server Pushback):

* retry attempts use exponential backoff (capped at ``maxBackoff``) with a
  deterministic ``floor(backoff * jitterFactor)`` jitter;
* a server pushback trailer either overrides the next backoff (and resets the
  backoff sequence) or asks the client to stop retrying;
* hedged attempts are sent on a fixed ``hedgingDelay`` schedule, as long as a
  previous attempt is still outstanding and no failure/pushback told the client
  to stop hedging; success/fatal status commits the RPC, outstanding attempts
  are cancelled;
* one token bucket is shared by every RPC.  It is adjusted once when an RPC
  finishes (failure: -1 token, success: +tokenRatio, capped at maxTokens) and
  only the *first* attempt of an RPC is rejected when the bucket is empty;
  retries and hedges of an already accepted RPC are never throttled.

Time is virtual milliseconds, processed as an event loop so that responses due
at the same millisecond are handled before dispatches.
"""

import heapq
import math
import re

STATUS = ("OK", "CANCELLED", "UNKNOWN", "INVALID_ARGUMENT", "DEADLINE_EXCEEDED", "NOT_FOUND",
          "ALREADY_EXISTS", "PERMISSION_DENIED", "RESOURCE_EXHAUSTED", "FAILED_PRECONDITION", "ABORTED",
          "OUT_OF_RANGE", "UNIMPLEMENTED", "INTERNAL", "UNAVAILABLE", "DATA_LOSS", "UNAUTHENTICATED")
_STATUS_INDEX = {name: index for index, name in enumerate(STATUS)}

MAX_POLICY_ATTEMPTS = 5

_DURATION_RE = re.compile(r"^\d+(?:\.\d{1,3})?s$")
_PUSHBACK_RE = re.compile(r"^[+-]?\d+$")


class RetryConfigError(ValueError):
    """Input document does not follow the case schema."""


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def parse_duration(value, field="duration"):
    """Parse a '<seconds>s' string (up to three decimals) into milliseconds."""
    if not isinstance(value, str) or not _DURATION_RE.match(value):
        raise RetryConfigError(field + " must be a duration string such as '0.25s'")
    return int(round(float(value[:-1]) * 1000))


def parse_status(value, field="status"):
    """Parse a status name (case-insensitive) or a 0-16 numeric code."""
    if _is_int(value) and 0 <= value <= 16:
        return STATUS[value]
    if isinstance(value, str):
        upper = value.upper()
        if upper in _STATUS_INDEX:
            return upper
    raise RetryConfigError(field + ": unknown status code " + repr(value))


def parse_pushback(value):
    """Parse a grpc-retry-pushback-ms trailer value.

    Returns the (signed) millisecond delay, or ``None`` when the trailer is
    absent / not parseable.  Per gRFC A6 an unparseable trailer simply means
    "no pushback".
    """
    if value is None or not isinstance(value, str) or not _PUSHBACK_RE.match(value):
        return None
    return int(value)


def _require_mapping(obj, field):
    if not isinstance(obj, dict):
        raise RetryConfigError(field + " must be an object")
    return obj


def load_retry_policy(raw):
    _require_mapping(raw, "retryPolicy")
    for field in ("maxAttempts", "initialBackoff", "maxBackoff", "backoffMultiplier",
                  "retryableStatusCodes"):
        if field not in raw:
            raise RetryConfigError("retryPolicy." + field + " is required")
    if not _is_int(raw["maxAttempts"]) or raw["maxAttempts"] <= 1:
        raise RetryConfigError("retryPolicy.maxAttempts must be an integer greater than 1")
    initial = parse_duration(raw["initialBackoff"], "retryPolicy.initialBackoff")
    max_backoff = parse_duration(raw["maxBackoff"], "retryPolicy.maxBackoff")
    if initial <= 0 or max_backoff <= 0:
        raise RetryConfigError("retryPolicy backoffs must be positive durations")
    multiplier = raw["backoffMultiplier"]
    if not _is_number(multiplier) or multiplier <= 0:
        raise RetryConfigError("retryPolicy.backoffMultiplier must be a positive number")
    codes = raw["retryableStatusCodes"]
    if not isinstance(codes, list) or not codes:
        raise RetryConfigError("retryPolicy.retryableStatusCodes must be a non-empty list")
    return {
        "kind": "retry",
        "max": min(raw["maxAttempts"], MAX_POLICY_ATTEMPTS),
        "initial": initial,
        "max_backoff": max_backoff,
        "multiplier": float(multiplier),
        "codes": {parse_status(code, "retryableStatusCodes") for code in codes},
    }


def load_hedging_policy(raw):
    _require_mapping(raw, "hedgingPolicy")
    if "maxAttempts" not in raw:
        raise RetryConfigError("hedgingPolicy.maxAttempts is required")
    if not _is_int(raw["maxAttempts"]) or raw["maxAttempts"] <= 1:
        raise RetryConfigError("hedgingPolicy.maxAttempts must be an integer greater than 1")
    delay = parse_duration(raw.get("hedgingDelay", "0s"), "hedgingPolicy.hedgingDelay")
    codes = raw.get("nonFatalStatusCodes", [])
    if not isinstance(codes, list):
        raise RetryConfigError("hedgingPolicy.nonFatalStatusCodes must be a list")
    return {
        "kind": "hedging",
        "max": min(raw["maxAttempts"], MAX_POLICY_ATTEMPTS),
        "delay": delay,
        "codes": {parse_status(code, "nonFatalStatusCodes") for code in codes},
    }


def load_throttling(raw):
    _require_mapping(raw, "retryThrottling")
    for field in ("maxTokens", "tokenRatio"):
        if field not in raw:
            raise RetryConfigError("retryThrottling." + field + " is required")
    max_tokens = raw["maxTokens"]
    if not _is_int(max_tokens) or not 1 <= max_tokens <= 1000:
        raise RetryConfigError("retryThrottling.maxTokens must be an integer between 1 and 1000")
    ratio = raw["tokenRatio"]
    if not _is_number(ratio) or ratio <= 0:
        raise RetryConfigError("retryThrottling.tokenRatio must be a positive number")
    return TokenBucket(max_tokens, ratio)


def load_rpc(raw, seen_ids):
    _require_mapping(raw, "rpcs[]")
    rpc_id = raw.get("id")
    if not isinstance(rpc_id, str) or not rpc_id:
        raise RetryConfigError("rpcs[].id must be a non-empty string")
    if rpc_id in seen_ids:
        raise RetryConfigError("duplicate rpc id " + repr(rpc_id))
    seen_ids.add(rpc_id)
    start = raw.get("start")
    if not _is_int(start) or start < 0:
        raise RetryConfigError("rpc " + repr(rpc_id) + ".start must be a non-negative integer")
    script = raw.get("attempts")
    if not isinstance(script, list) or not script:
        raise RetryConfigError("rpc " + repr(rpc_id) + ".attempts must be a non-empty list")
    normalized = []
    for index, resp in enumerate(script, 1):
        _require_mapping(resp, "rpc " + repr(rpc_id) + ".attempts[" + str(index) + "]")
        if "status" not in resp:
            raise RetryConfigError("rpc " + repr(rpc_id) + " attempt " + str(index) + " status is required")
        status = parse_status(resp["status"], "rpc " + repr(rpc_id) + " attempt " + str(index) + " status")
        latency = resp.get("latency")
        if not _is_int(latency) or latency < 0:
            raise RetryConfigError("rpc " + repr(rpc_id) + " attempt " + str(index)
                                   + " latency must be a non-negative integer")
        pushback = resp.get("pushback")
        if pushback is not None and not isinstance(pushback, str):
            raise RetryConfigError("rpc " + repr(rpc_id) + " attempt " + str(index)
                                   + " pushback must be a string or null")
        normalized.append({"status": status, "latency": latency, "pushback": pushback})
    return {"id": rpc_id, "start": start, "attempts": normalized}


class TokenBucket:
    """gRFC A6 retry-throttling token bucket, kept in integer milli-tokens."""

    def __init__(self, max_tokens, token_ratio):
        self.capacity_milli = max_tokens * 1000
        # tokenRatio is truncated to three decimals.
        self.ratio_milli = int(token_ratio * 1000)
        if self.ratio_milli <= 0:
            raise RetryConfigError("retryThrottling.tokenRatio must be a positive number")
        self.milli = self.capacity_milli

    def record_success(self):
        self.milli = min(self.capacity_milli, self.milli + self.ratio_milli)

    def record_failure(self):
        self.milli -= 1000

    def available(self):
        return self.milli > 0

    def snapshot(self):
        whole, fraction = divmod(self.milli, 1000)
        if fraction == 0:
            return whole
        # milli-tokens are integers, so the fractional part has at most 3 digits.
        return whole + fraction / 1000


class _RpcState:
    def __init__(self, index, spec, policy):
        self.index = index
        self.id = spec["id"]
        self.start = spec["start"]
        self.script = spec["attempts"]
        self.policy = policy
        self.attempts = []
        self.in_flight = 0
        self.done = False
        self.hedge_blocked = False
        self.hedge_commit = None  # (attempt n, status) of the first hedge-stopping response
        self.backoff = policy["initial"] if policy is not None and policy["kind"] == "retry" else 0
        self.status = None
        self.reason = None
        self.committed = None
        self.end = None

    @property
    def max_attempts(self):
        return self.policy["max"] if self.policy is not None else 1

    def output(self):
        kind = self.policy["kind"] if self.policy is not None else "none"
        return {"id": self.id, "policy": kind, "status": self.status, "reason": self.reason,
                "committed": self.committed, "end": self.end,
                "attempts": [dict(attempt) for attempt in self.attempts]}


def _finalize(rpc, committed, now, status, reason, bucket):
    rpc.done = True
    rpc.status = status
    rpc.reason = reason
    rpc.committed = committed
    rpc.end = now
    rpc.in_flight = 0
    for attempt in rpc.attempts:
        if attempt["outcome"] is None:  # still outstanding -> cancelled
            attempt["outcome"] = "CANCELLED"
            attempt["end"] = now
            attempt["tokens"] = None
    if bucket is not None:
        if reason == "SUCCESS":
            bucket.record_success()
        else:
            bucket.record_failure()


def _send_attempt(rpc, now, n, heap):
    if n - 1 >= len(rpc.script):
        raise RetryConfigError("rpc " + repr(rpc.id) + " has no scripted response for attempt " + str(n))
    resp = rpc.script[n - 1]
    rpc.attempts.append({"n": n, "start": now, "end": None, "outcome": None, "tokens": None})
    rpc.in_flight += 1
    # phase 0: responses are handled before phase 1 dispatches at the same ms.
    heapq.heappush(heap, (now + resp["latency"], 0, rpc.index, n, resp))
    if rpc.policy is not None and rpc.policy["kind"] == "hedging" and len(rpc.attempts) < rpc.max_attempts:
        heapq.heappush(heap, (now + rpc.policy["delay"], 1, rpc.index, n + 1, "hedge"))


def _handle_dispatch(rpc, now, n, kind, bucket, heap):
    if rpc.done or rpc.hedge_blocked:
        return
    # Throttling only applies to the first attempt of an RPC; retries/hedges of
    # an accepted RPC always go out.
    if kind == "first" and bucket is not None and not bucket.available():
        rpc.done = True
        rpc.status = "UNAVAILABLE"
        rpc.reason = "THROTTLED"
        rpc.committed = 0
        rpc.end = now
        return
    if len(rpc.attempts) >= rpc.max_attempts:
        return
    _send_attempt(rpc, now, n, heap)


def _handle_response(rpc, now, n, resp, bucket, heap, jitter):
    if rpc.done:
        return  # response of an attempt cancelled when the RPC committed
    rpc.in_flight -= 1
    attempt = rpc.attempts[n - 1]
    attempt["end"] = now
    attempt["outcome"] = resp["status"]
    status = resp["status"]
    policy = rpc.policy
    pushback = parse_pushback(resp.get("pushback"))

    if policy is not None and policy["kind"] == "hedging":
        if status == "OK":
            _finalize(rpc, n, now, status, "SUCCESS", bucket)
        elif pushback is not None:
            # Per gRFC A6 a pushback trailer on any hedged attempt stops all
            # further hedged calls, whatever the status code is.
            rpc.hedge_blocked = True
            if rpc.hedge_commit is None:
                rpc.hedge_commit = (n, status)
            if rpc.in_flight == 0:
                committed, commit_status = rpc.hedge_commit
                _finalize(rpc, committed, now, commit_status, "ATTEMPTS_EXHAUSTED", bucket)
        elif status not in policy["codes"]:
            # A fatal status commits the whole hedged RPC immediately.
            _finalize(rpc, n, now, status, "FATAL_STATUS", bucket)
        else:
            # A non-fatal failure stops further hedges; wait for the
            # outstanding attempts and commit once they all settle.  The
            # application receives the status of the first such failure.
            rpc.hedge_blocked = True
            if rpc.hedge_commit is None:
                rpc.hedge_commit = (n, status)
            if rpc.in_flight == 0:
                committed, commit_status = rpc.hedge_commit
                _finalize(rpc, committed, now, commit_status, "ATTEMPTS_EXHAUSTED", bucket)
    else:
        retryable = policy is not None and status in policy["codes"]
        if status == "OK":
            _finalize(rpc, n, now, status, "SUCCESS", bucket)
        elif not retryable:
            _finalize(rpc, n, now, status, "FATAL_STATUS", bucket)
        elif pushback is not None and pushback < 0:
            # Explicit server pushback asking the client to stop retrying.
            _finalize(rpc, n, now, status, "PUSHBACK_STOP", bucket)
        elif len(rpc.attempts) >= policy["max"]:
            _finalize(rpc, n, now, status, "ATTEMPTS_EXHAUSTED", bucket)
        else:
            if pushback is not None:  # non-negative pushback overrides backoff
                delay = pushback
                rpc.backoff = policy["initial"]
            else:
                delay = math.floor(rpc.backoff * jitter)
                rpc.backoff = min(rpc.backoff * policy["multiplier"], policy["max_backoff"])
            heapq.heappush(heap, (now + delay, 1, rpc.index, n + 1, "retry"))

    attempt["tokens"] = bucket.snapshot() if bucket is not None else None


def evaluate_case(case):
    if not isinstance(case, dict) or not case.get("name") or not isinstance(case.get("name"), str):
        raise RetryConfigError("case needs a non-empty name")
    if not isinstance(case.get("rpcs"), list) or not case["rpcs"]:
        raise RetryConfigError("case needs a non-empty rpcs list")
    config = case.get("config")
    if config is None:
        config = {}
    _require_mapping(config, "config")
    if "retryPolicy" in config and "hedgingPolicy" in config:
        raise RetryConfigError("config may set retryPolicy or hedgingPolicy, not both")

    policy = None
    if "retryPolicy" in config:
        policy = load_retry_policy(config["retryPolicy"])
    elif "hedgingPolicy" in config:
        policy = load_hedging_policy(config["hedgingPolicy"])

    bucket = load_throttling(config["retryThrottling"]) if "retryThrottling" in config else None

    jitter = config.get("jitterFactor", 1)
    if not _is_number(jitter) or not 0 < jitter <= 1:
        raise RetryConfigError("jitterFactor must be a number in (0, 1]")

    seen_ids = set()
    specs = [load_rpc(raw, seen_ids) for raw in case["rpcs"]]
    states = [_RpcState(index, spec, policy) for index, spec in enumerate(specs)]

    # Heap entries: (time, phase, rpc index, attempt number, payload).
    # phase 0 = response, phase 1 = dispatch, so responses win at equal time.
    events = []
    for rpc in states:
        heapq.heappush(events, (rpc.start, 1, rpc.index, 1, "first"))

    while events:
        now = events[0][0]
        due = []
        while events and events[0][0] == now:
            due.append(heapq.heappop(events))
        # Within one millisecond every response is handled before any dispatch
        # (README ordering), and each phase keeps rpc-index / attempt order.
        responses = sorted((item for item in due if item[1] == 0),
                           key=lambda item: (item[2], item[3]))
        dispatches = sorted((item for item in due if item[1] == 1),
                            key=lambda item: (item[2], item[3]))
        for _time, phase, index, n, payload in responses:
            _handle_response(states[index], now, n, payload, bucket, events, jitter)
        for _time, phase, index, n, payload in dispatches:
            _handle_dispatch(states[index], now, n, payload, bucket, events)

    return {"name": case["name"], "valid": True, "error": None,
            "rpcs": [rpc.output() for rpc in states],
            "tokens": bucket.snapshot() if bucket is not None else None}
