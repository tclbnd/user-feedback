"""Replay HTTP responses and retry activity for an upstream cluster.

Semantics follow Envoy's outlier detection and circuit breaking:

* consecutive_5xx / consecutive_local_origin_failure ejection, with the
  split_external_local_origin_errors switch controlling whether local origin
  failures also feed the external 5xx counters;
* max_ejection_percent and last-healthy-host gates record a ``denied`` entry
  instead of ejecting;
* exponential ejection backoff capped at max_ejection_time_ms;
* per-interval success rate detection over request volume;
* retry budget computed from active + pending requests with a floor and a
  ceiling, exactly like Envoy's retry budget circuit breaker.
"""
import math

DEFAULTS = {
    "consecutive_5xx": 5,
    "consecutive_local_origin_failure": 5,
    "split_external_local_origin_errors": False,
    "base_ejection_time_ms": 30000,
    "max_ejection_time_ms": 300000,
    "max_ejection_percent": 10,
    "success_rate_minimum_hosts": 5,
    "success_rate_request_volume": 100,
    "success_rate_stdev_factor": 1900,
    "retry_budget_percent": 20.0,
    "min_retry_concurrency": 3,
}

LOCAL_FAILURES = ("connect_failed", "timeout", "reset")
_INT_KEYS = (
    "consecutive_5xx",
    "consecutive_local_origin_failure",
    "base_ejection_time_ms",
    "max_ejection_time_ms",
    "max_ejection_percent",
    "success_rate_minimum_hosts",
    "success_rate_request_volume",
    "success_rate_stdev_factor",
    "min_retry_concurrency",
)


class OutlierError(ValueError):
    """Invalid case input."""


def _is_int(value):
    # bool is a subclass of int but never a valid numeric config here.
    return type(value) is int


def load_config(raw):
    if raw is None:
        return dict(DEFAULTS)
    if not isinstance(raw, dict):
        raise OutlierError("config must be an object")
    cfg = {**DEFAULTS, **raw}
    for key in _INT_KEYS:
        if not _is_int(cfg[key]) or cfg[key] < 0:
            raise OutlierError(f"config.{key} must be a non-negative integer")
    if not isinstance(cfg["split_external_local_origin_errors"], bool):
        raise OutlierError("config.split_external_local_origin_errors must be a boolean")
    if cfg["max_ejection_percent"] > 100:
        raise OutlierError("config.max_ejection_percent must be within 0..100")
    if isinstance(cfg["retry_budget_percent"], bool) or not isinstance(cfg["retry_budget_percent"], (int, float)):
        raise OutlierError("config.retry_budget_percent must be a number")
    if not 0 <= cfg["retry_budget_percent"] <= 100:
        raise OutlierError("config.retry_budget_percent must be within 0..100")
    return cfg


def _round4(value):
    rounded = round(value, 4)
    # Normalise -0.0 so the report never carries a negative zero.
    return 0.0 if rounded == 0 else rounded


class Detector:
    def __init__(self, cfg, hosts):
        self.cfg = cfg
        self.hosts = {
            host: dict(host=host, ejected=False, ejection_count=0,
                       consecutive_5xx=0, consecutive_local_origin_failure=0,
                       interval_requests=0, interval_failures=0)
            for host in hosts
        }
        self.until = {}
        self.active_retries = 0
        self.ejections = []
        self.denied = []
        self.unejections = []
        self.rounds = []
        self.retries = []

    # -- ejection ---------------------------------------------------------

    def _ejection_cap(self):
        # Envoy: ceil(max_ejection_percent / 100 * number_of_hosts).
        return math.ceil(self.cfg["max_ejection_percent"] / 100 * len(self.hosts))

    def _try_eject(self, host, t, reason):
        """Apply the percent / last-healthy-host gates, then eject."""
        ejected_now = sum(1 for state in self.hosts.values() if state["ejected"])
        if ejected_now >= self._ejection_cap():
            self.denied.append(dict(t=t, host=host, reason=reason, cause="MAX_EJECTION_PERCENT"))
            return
        # Always keep at least one healthy host: with N hosts, at most N-1 may
        # be ejected, regardless of the configured percentage.
        if ejected_now >= len(self.hosts) - 1:
            self.denied.append(dict(t=t, host=host, reason=reason, cause="LAST_HEALTHY_HOST"))
            return
        state = self.hosts[host]
        state["ejection_count"] += 1
        duration = min(self.cfg["base_ejection_time_ms"] * state["ejection_count"],
                       self.cfg["max_ejection_time_ms"])
        state["ejected"] = True
        self.until[host] = t + duration
        if reason == "consecutive_5xx":
            state["consecutive_5xx"] = 0
        elif reason == "consecutive_local_origin_failure":
            state["consecutive_local_origin_failure"] = 0
        # success_rate ejections do not reset the consecutive counters.
        self.ejections.append(dict(t=t, host=host, reason=reason,
                                   ejection_count=state["ejection_count"], duration_ms=duration))

    # -- per-request events ----------------------------------------------

    def on_response(self, host, t, status, count=1):
        state = self.hosts[host]
        if state["ejected"]:
            return
        state["interval_requests"] += count
        if status < 500:
            state["consecutive_5xx"] = 0
            return
        state["interval_failures"] += count
        state["consecutive_5xx"] += count
        threshold = self.cfg["consecutive_5xx"]
        if threshold and state["consecutive_5xx"] >= threshold:
            self._try_eject(host, t, "consecutive_5xx")

    def on_local(self, host, t, result, count=1):
        state = self.hosts[host]
        if state["ejected"]:
            return
        split = self.cfg["split_external_local_origin_errors"]
        if result == "success":
            state["consecutive_local_origin_failure"] = 0
            if not split:
                # Local success is mapped onto the external 5xx detector too.
                state["consecutive_5xx"] = 0
            return
        state["consecutive_local_origin_failure"] += count
        if not split:
            # Without splitting, local origin failures also drive 5xx ejection.
            state["consecutive_5xx"] += count
        local_threshold = self.cfg["consecutive_local_origin_failure"]
        if local_threshold and state["consecutive_local_origin_failure"] >= local_threshold:
            self._try_eject(host, t, "consecutive_local_origin_failure")
            if state["ejected"]:
                return
        ext_threshold = self.cfg["consecutive_5xx"]
        if not split and ext_threshold and state["consecutive_5xx"] >= ext_threshold:
            self._try_eject(host, t, "consecutive_5xx")

    # -- interval: un-ejection and success rate detection ----------------

    def on_interval(self, t):
        # Envoy un-ejects expired hosts first, so they can take traffic again
        # before the success rate detector evaluates the round.
        for host, state in self.hosts.items():
            if host in self.until and t >= self.until[host]:
                del self.until[host]
                state["ejected"] = False
                self.unejections.append(dict(t=t, host=host))

        cfg = self.cfg
        qualified = [state for state in self.hosts.values()
                     if state["interval_requests"] >= cfg["success_rate_request_volume"]]
        round_entry = dict(t=t, qualified_hosts=len(qualified), mean=None, stdev=None, threshold=None)
        if len(qualified) >= cfg["success_rate_minimum_hosts"]:
            rates = [(s["interval_requests"] - s["interval_failures"])
                     * 100.0 / s["interval_requests"] for s in qualified]
            mean = sum(rates) / len(rates)
            stdev = math.sqrt(sum((rate - mean) ** 2 for rate in rates) / len(rates))
            threshold = mean - stdev * cfg["success_rate_stdev_factor"] / 1000.0
            round_entry["mean"] = _round4(mean)
            round_entry["stdev"] = _round4(stdev)
            round_entry["threshold"] = _round4(threshold)
            # Decide against the unrounded threshold, mirroring Envoy's compare.
            for state, rate in zip(qualified, rates):
                if not state["ejected"] and rate < threshold:
                    self._try_eject(state["host"], t, "success_rate")

        for state in self.hosts.values():
            state["interval_requests"] = 0
            state["interval_failures"] = 0
        self.rounds.append(round_entry)

    # -- retry budget -----------------------------------------------------

    def on_retry(self, t, active, pending=0):
        cfg = self.cfg
        budgeted = math.ceil((active + pending) * cfg["retry_budget_percent"] / 100.0)
        limit = max(cfg["min_retry_concurrency"], budgeted)
        allowed = self.active_retries < limit
        if allowed:
            self.active_retries += 1
        self.retries.append(dict(t=t, allowed=allowed, limit=limit,
                                 active_retries=self.active_retries))

    def result(self):
        return dict(ejections=self.ejections, denied=self.denied,
                    unejections=self.unejections, success_rate_rounds=self.rounds,
                    retries=self.retries, hosts=[
                        dict(host=state["host"], ejected=state["ejected"],
                             ejection_count=state["ejection_count"],
                             consecutive_5xx=state["consecutive_5xx"],
                             consecutive_local_origin_failure=state["consecutive_local_origin_failure"])
                        for state in self.hosts.values()
                    ])


def evaluate_case(payload):
    if not isinstance(payload, dict):
        raise OutlierError("case payload must be an object")
    name = payload.get("name")
    hosts = payload.get("hosts")
    events = payload.get("events")
    if not isinstance(name, str) or not name:
        raise OutlierError("expected a non-empty name")
    if not isinstance(hosts, list) or not hosts:
        raise OutlierError("expected a non-empty list of upstream hosts")
    if any(not isinstance(host, str) or not host for host in hosts):
        raise OutlierError("hosts must be non-empty strings")
    if len(set(hosts)) != len(hosts):
        raise OutlierError("hosts must be unique")
    if not isinstance(events, list):
        raise OutlierError("events must be a list")

    detector = Detector(load_config(payload.get("config")), hosts)
    last = -1
    for event in events:
        if not isinstance(event, dict):
            raise OutlierError("each event must be an object")
        t, kind = event.get("t"), event.get("type")
        if not _is_int(t) or t < 0:
            raise OutlierError("event.t must be a non-negative integer")
        if t < last:
            raise OutlierError("event times must be nondecreasing")
        last = t
        if not isinstance(kind, str):
            raise OutlierError("event.type must be a string")
        if kind in ("response", "local") and event.get("host") not in detector.hosts:
            raise OutlierError(f"unknown host: {event.get('host')}")

        if kind == "response":
            status, count = event.get("status"), event.get("count", 1)
            if not _is_int(status) or not 100 <= status <= 599:
                raise OutlierError("response.status must be an integer within 100..599")
            if not _is_int(count) or count < 1:
                raise OutlierError("count must be a positive integer")
            detector.on_response(event["host"], t, status, count)
        elif kind == "local":
            result, count = event.get("result"), event.get("count", 1)
            if result not in ("success",) + LOCAL_FAILURES:
                raise OutlierError("local.result must be success, connect_failed, timeout or reset")
            if not _is_int(count) or count < 1:
                raise OutlierError("count must be a positive integer")
            detector.on_local(event["host"], t, result, count)
        elif kind == "interval":
            detector.on_interval(t)
        elif kind == "retry":
            active, pending = event.get("active_requests"), event.get("pending_requests", 0)
            if not _is_int(active) or active < 0 or not _is_int(pending) or pending < 0:
                raise OutlierError("retry concurrency values must be non-negative integers")
            detector.on_retry(t, active, pending)
        elif kind == "retry_done":
            detector.active_retries = max(0, detector.active_retries - 1)
        else:
            raise OutlierError(f"unknown event: {kind}")
    return dict(name=name, valid=True, error=None, result=detector.result())
