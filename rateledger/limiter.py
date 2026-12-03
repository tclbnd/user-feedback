"""Atomic multi-tenant rate-limit ledger.

Two rule kinds are supported, both implemented with exact integer arithmetic
only (no floating point anywhere on the hot path):

* ``token_bucket`` -- the bucket is stored in scaled integer ``units`` where
  one token equals ``refill_ms`` units.  Refill accrues
  ``delta_ms * refill_tokens`` units per elapsed millisecond and the bucket
  is capped at ``capacity * refill_ms`` units.
* ``sliding_window`` -- an append-only log of ``(timestamp_ms, cost)``
  entries; the active set is the strict left-open, right-closed interval
  ``(now_ms - window_ms, now_ms]`` (entries with
  ``entry_ts <= now_ms - window_ms`` are evicted).

A single ``check`` may match several rules (tenant tier rules plus tenant
inline rules, filtered by endpoint).  Every matching rule is evaluated as a
pure plan against the committed state; state is mutated only when *all*
rules pass.  On any violation the whole request is discarded, so no passing
rule retains a deduction.
"""

from .rfc3339 import RateLimitError, parse_rfc3339

__all__ = ["RateLedger", "evaluate_case"]

_FORBIDDEN_ID_CHARS = set('";,')


def _strict_positive_int(value):
    """True for real ``int`` values (booleans are rejected as ints)."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _validate_rule(rule, seen_ids):
    """Validate one rule dict; return the normalized rule dict."""
    if not isinstance(rule, dict):
        raise RateLimitError("each rule must be an object")

    rule_id = rule.get("id")
    if not isinstance(rule_id, str) or not rule_id:
        raise RateLimitError("rule id must be a non-empty string")
    for ch in rule_id:
        if ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F or ch in _FORBIDDEN_ID_CHARS:
            raise RateLimitError(f"rule id contains unsupported characters: {rule_id!r}")
    if rule_id in seen_ids:
        raise RateLimitError(f"duplicate rule id: {rule_id!r}")
    seen_ids.add(rule_id)

    rule_type = rule.get("type")
    if rule_type not in ("token_bucket", "sliding_window"):
        raise RateLimitError(
            f"rule {rule_id!r} has invalid type {rule_type!r}; "
            "expected 'token_bucket' or 'sliding_window'"
        )

    endpoints = rule.get("endpoints", ["*"])
    if "endpoints" in rule:
        if (
            not isinstance(endpoints, list)
            or not endpoints
            or any(not isinstance(ep, str) or not ep for ep in endpoints)
        ):
            raise RateLimitError(
                f"rule {rule_id!r} endpoints must be a non-empty list of strings"
            )

    if rule_type == "token_bucket":
        for field in ("capacity", "refill_tokens", "refill_ms"):
            if not _strict_positive_int(rule.get(field)):
                raise RateLimitError(
                    f"rule {rule_id!r} field {field!r} must be a positive integer"
                )
    else:
        for field in ("limit", "window_ms"):
            if not _strict_positive_int(rule.get(field)):
                raise RateLimitError(
                    f"rule {rule_id!r} field {field!r} must be a positive integer"
                )

    return rule


class RateLedger:
    """Tenant-scoped atomic rate-limit ledger."""

    def __init__(self, tiers, tenants):
        self.tiers = self._normalize_tiers(tiers)
        self.tenants = self._normalize_tenants(tenants)
        # State keyed by (tenant_id, rule_id).
        self.states = {}
        # Per-tenant monotonic high-water mark of check timestamps (ms).
        self._last_check_ms = {}

    # ------------------------------------------------------------------
    # Configuration normalization / validation
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_tiers(tiers):
        if tiers is None:
            return {}
        if not isinstance(tiers, dict):
            raise RateLimitError("tiers must be an object")
        seen_ids = set()
        normalized = {}
        for tier_name, tier in tiers.items():
            if not isinstance(tier, dict) or not isinstance(tier.get("rules"), list):
                raise RateLimitError(
                    f"tier {tier_name!r} must be an object with a 'rules' list"
                )
            normalized[tier_name] = {
                "rules": [_validate_rule(rule, seen_ids) for rule in tier["rules"]]
            }
        return normalized

    def _normalize_tenants(self, tenants):
        if tenants is None:
            return {}
        if not isinstance(tenants, dict):
            raise RateLimitError("tenants must be an object")
        # Rule ids are unique across the whole case (tier + inline rules).
        seen_ids = set()
        # Re-validate tier rules into the same global id space by rebuilding
        # the seen set from already-normalized tiers.
        for tier in self.tiers.values():
            for rule in tier["rules"]:
                seen_ids.add(rule["id"])
        normalized = {}
        for tenant_id, info in tenants.items():
            if not isinstance(tenant_id, str) or not tenant_id:
                raise RateLimitError("tenant id must be a non-empty string")
            if isinstance(info, str):
                tier_name = info
                inline_rules = []
            elif isinstance(info, dict):
                tier_name = info.get("tier")
                inline_rules = info.get("rules", [])
                if "rules" in info and not isinstance(info["rules"], list):
                    raise RateLimitError(
                        f"tenant {tenant_id!r} inline rules must be a list"
                    )
            else:
                raise RateLimitError(
                    f"tenant {tenant_id!r} must map to a tier name or a policy object"
                )
            if tier_name not in self.tiers:
                raise RateLimitError(
                    f"tenant {tenant_id!r} references unknown tier: {tier_name!r}"
                )
            if not isinstance(inline_rules, list):
                raise RateLimitError(f"tenant {tenant_id!r} rules must be a list")
            normalized[tenant_id] = {
                "tier": tier_name,
                "rules": [_validate_rule(rule, seen_ids) for rule in inline_rules],
            }
        return normalized

    # ------------------------------------------------------------------
    # Rule selection / state
    # ------------------------------------------------------------------
    def _rules_for(self, tenant, endpoint):
        info = self.tenants.get(tenant)
        if info is None:
            raise RateLimitError(f"unknown tenant: {tenant!r}")
        rules = list(self.tiers[info["tier"]]["rules"])
        rules.extend(info["rules"])
        matched = []
        for rule in rules:
            endpoints = rule.get("endpoints", ["*"])
            if "*" in endpoints or endpoint in endpoints:
                matched.append(rule)
        return matched

    def _state(self, tenant, rule):
        key = (tenant, rule["id"])
        state = self.states.get(key)
        if state is None:
            if rule["type"] == "token_bucket":
                state = {"units": rule["capacity"] * rule["refill_ms"], "last_ms": None}
            else:
                state = {"log": []}
            self.states[key] = state
        return state

    @staticmethod
    def _check_clock(clock, tenant, now_ms):
        last_ms = clock.get(tenant)
        if last_ms is not None and now_ms < last_ms:
            raise RateLimitError(
                f"per-tenant timestamp regression for {tenant!r}: "
                f"{now_ms} < last {last_ms}"
            )

    # ------------------------------------------------------------------
    # Pure planning: no state is touched here.
    # ------------------------------------------------------------------
    def _plan_token_bucket(self, tenant, rule, now_ms, cost):
        capacity = rule["capacity"]
        refill_tokens = rule["refill_tokens"]
        refill_ms = rule["refill_ms"]
        max_units = capacity * refill_ms
        need_units = cost * refill_ms

        state = self._state(tenant, rule)
        current_units = state["units"]
        last_ms = state["last_ms"]
        delta_ms = 0 if last_ms is None else max(0, now_ms - last_ms)
        # Exact integer fixed-point refill; clamp at burst capacity.
        avail_units = min(max_units, current_units + delta_ms * refill_tokens)

        permanent = cost > capacity
        if permanent:
            allowed = False
            wait_ms = None
            snap_units = avail_units
            new_state = {"units": avail_units, "last_ms": now_ms}
        elif avail_units >= need_units:
            allowed = True
            wait_ms = 0
            post_units = avail_units - need_units
            snap_units = post_units
            new_state = {"units": post_units, "last_ms": now_ms}
        else:
            allowed = False
            # Ceiling of exact deficit in milliseconds.
            wait_ms = (need_units - avail_units + refill_tokens - 1) // refill_tokens
            snap_units = avail_units
            new_state = {"units": avail_units, "last_ms": now_ms}

        missing_units = max_units - snap_units
        reset_ms = (missing_units + refill_tokens - 1) // refill_tokens
        remaining = snap_units // refill_ms
        remaining_micro = (snap_units * 1_000_000) // refill_ms
        reset_sec = (reset_ms + 999) // 1000
        policy_w_sec = (refill_ms + 999) // 1000

        dimension = {
            "rule_id": rule["id"],
            "type": "token_bucket",
            "limit": capacity,
            "remaining": remaining,
            "remaining_micro": remaining_micro,
            "reset_ms": reset_ms,
            "reset_sec": reset_sec,
            "policy_w_sec": policy_w_sec,
            "allowed": allowed,
        }
        return {
            "rule_id": rule["id"],
            "allowed": allowed,
            "wait_ms": wait_ms,
            "dimension": dimension,
            "commit_state": new_state,
        }

    def _plan_sliding_window(self, tenant, rule, now_ms, cost, snapshot=False):
        limit = rule["limit"]
        window_ms = rule["window_ms"]

        state = self._state(tenant, rule)
        # Strict left-open / right-closed window (now-window, now]:
        # an entry exactly at now-window is outside and must be evicted.
        cutoff = now_ms - window_ms
        active_log = [(ts, amount) for ts, amount in state["log"] if ts > cutoff]
        used = sum(amount for _, amount in active_log)

        if snapshot:
            # Read-only inspection: report the projected window without
            # appending any (zero-cost) entry and without committing.
            allowed = True
            wait_ms = None
            snapshot_log = active_log
            new_log = list(active_log)
            snap_used = used
        elif cost > limit:
            allowed = False
            wait_ms = None
            snapshot_log = active_log
            new_log = list(active_log)
            snap_used = used
        elif used + cost <= limit:
            allowed = True
            wait_ms = 0
            snapshot_log = active_log + [(now_ms, cost)]
            new_log = snapshot_log
            snap_used = used + cost
        else:
            allowed = False
            # Accumulate oldest entries until expiring them frees enough
            # quota; the entry that closes the gap sets the exact wait.
            needed_free = used + cost - limit
            freed = 0
            release_ts = None
            for ts, amount in active_log:
                freed += amount
                if freed >= needed_free:
                    release_ts = ts
                    break
            if release_ts is None:  # pragma: no cover - arithmetic invariant
                raise RateLimitError(f"internal window accounting error for {rule['id']!r}")
            wait_ms = (release_ts + window_ms) - now_ms
            snapshot_log = active_log
            new_log = list(active_log)
            snap_used = used

        if snapshot_log:
            oldest_ts = snapshot_log[0][0]
            reset_ms = (oldest_ts + window_ms) - now_ms
        else:
            reset_ms = 0
        reset_sec = (reset_ms + 999) // 1000
        policy_w_sec = (window_ms + 999) // 1000

        dimension = {
            "rule_id": rule["id"],
            "type": "sliding_window",
            "limit": limit,
            "remaining": max(0, limit - snap_used),
            "reset_ms": reset_ms,
            "reset_sec": reset_sec,
            "policy_w_sec": policy_w_sec,
            "allowed": allowed,
        }
        return {
            "rule_id": rule["id"],
            "allowed": allowed,
            "wait_ms": wait_ms,
            "dimension": dimension,
            "commit_state": {"log": new_log},
        }

    def _plan_rule(self, tenant, rule, now_ms, cost, snapshot=False):
        if rule["type"] == "token_bucket":
            return self._plan_token_bucket(tenant, rule, now_ms, cost)
        return self._plan_sliding_window(
            tenant, rule, now_ms, cost, snapshot=snapshot
        )

    # ------------------------------------------------------------------
    # Headers
    # ------------------------------------------------------------------
    @staticmethod
    def _build_headers(dimensions, retry_after_sec):
        rate_limit = ", ".join(
            f'"{d["rule_id"]}";r={d["remaining"]};t={d["reset_sec"]}'
            for d in dimensions
        )
        policy = ", ".join(
            f'"{d["rule_id"]}";q={d["limit"]};w={d["policy_w_sec"]}'
            for d in dimensions
        )
        headers = {
            "RateLimit": rate_limit,
            "RateLimit-Policy": policy,
        }
        if retry_after_sec is not None and retry_after_sec > 0:
            headers["Retry-After"] = str(retry_after_sec)
        return dict(sorted(headers.items()))

    @staticmethod
    def _public_dimensions(plans, include_allowed):
        dims = []
        for plan in plans:
            dim = {k: v for k, v in plan["dimension"].items() if k != "policy_w_sec"}
            if not include_allowed:
                dim.pop("allowed", None)
            dims.append(dim)
        return dims

    # ------------------------------------------------------------------
    # Public operations
    # ------------------------------------------------------------------
    def check(self, tenant, timestamp, cost=1, endpoint="*"):
        # Operation cost is a plain integer (default 1); booleans are not
        # integers and negative costs are not meaningful for a billing ledger.
        if not isinstance(cost, int) or isinstance(cost, bool) or cost < 0:
            raise RateLimitError("check cost must be a non-negative integer")
        if not isinstance(endpoint, str) or not endpoint:
            endpoint = "*"
        parsed = parse_rfc3339(timestamp)
        now_ms = parsed["epoch_ms"]

        self._check_clock(self._last_check_ms, tenant, now_ms)
        # A processed check advances the tenant monotonic clock even when the
        # request is ultimately rejected (rejection is not a timestamp
        # regression).  Inspect never touches this mark.
        self._last_check_ms[tenant] = now_ms

        rules = self._rules_for(tenant, endpoint)

        # Atomic pre-check: evaluate every matching rule against committed
        # state without mutating anything.
        plans = [self._plan_rule(tenant, rule, now_ms, cost) for rule in rules]

        all_passed = all(plan["allowed"] for plan in plans)
        if all_passed:
            # Single commit point: every rule applies together.
            for rule, plan in zip(rules, plans):
                self.states[(tenant, rule["id"])] = plan["commit_state"]
            allowed = True
            status = 200
            retry_after_ms = 0
            retry_after_sec = 0
            violated = []
            headers = self._build_headers(
                [plan["dimension"] for plan in plans], None
            )
        else:
            # Whole-request rollback: discard every plan.  No state was
            # mutated during planning, so passing rules retain their exact
            # prior quota.
            violated = [
                plan["rule_id"] for plan in plans if not plan["allowed"]
            ]
            waits = [
                plan["wait_ms"] for plan in plans if not plan["allowed"]
            ]
            if any(wait is None for wait in waits):
                # A rule whose cost exceeds the hard capacity/limit can never
                # be satisfied by waiting.
                retry_after_ms = None
                retry_after_sec = None
                retry_header_sec = None
            else:
                retry_after_ms = max(waits)
                retry_after_sec = (retry_after_ms + 999) // 1000
                retry_header_sec = retry_after_sec
            allowed = False
            status = 429
            headers = self._build_headers(
                [plan["dimension"] for plan in plans], retry_header_sec
            )

        return {
            "tenant": tenant,
            "endpoint": endpoint,
            "epoch_ms": now_ms,
            "allowed": allowed,
            "status": status,
            "retry_after_ms": retry_after_ms,
            "retry_after_sec": retry_after_sec,
            "violated_rules": violated,
            "dimensions": self._public_dimensions(plans, include_allowed=True),
            "headers": headers,
        }

    def inspect(self, tenant, timestamp, endpoint="*"):
        if not isinstance(endpoint, str) or not endpoint:
            endpoint = "*"
        parsed = parse_rfc3339(timestamp)
        now_ms = parsed["epoch_ms"]

        # Inspect is read-only: it honours the monotonic clock but never
        # advances it and never commits refill or window evictions.
        self._check_clock(self._last_check_ms, tenant, now_ms)

        rules = self._rules_for(tenant, endpoint)
        plans = [
            self._plan_rule(tenant, rule, now_ms, cost=0, snapshot=True)
            for rule in rules
        ]
        # Snapshots never commit projected refill/eviction and never consume
        # quota; the synthetic allowed flag is dropped from the dimensions.
        dimensions = self._public_dimensions(plans, include_allowed=False)
        headers = self._build_headers(
            [plan["dimension"] for plan in plans], None
        )
        return {
            "tenant": tenant,
            "endpoint": endpoint,
            "epoch_ms": now_ms,
            "dimensions": dimensions,
            "headers": headers,
        }


def evaluate_case(case, default_name="case"):
    """Run a JSON case document and return the canonical report dict."""
    name = (
        case.get("name")
        if isinstance(case, dict) and isinstance(case.get("name"), str) and case["name"]
        else default_name
    )
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise RateLimitError("case must be an object with an operations list")

        ledger = RateLedger(case.get("tiers"), case.get("tenants"))
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict):
                raise RateLimitError("each operation must be an object")
            kind = op.get("op")
            if kind == "parse_time":
                out = parse_rfc3339(op.get("timestamp"))
            elif kind == "check":
                cost = op.get("cost", 1)
                if cost is None:
                    cost = 1
                out = ledger.check(
                    op.get("tenant"),
                    op.get("timestamp"),
                    cost=cost,
                    endpoint=op.get("endpoint", "*"),
                )
            elif kind == "inspect":
                out = ledger.inspect(
                    op.get("tenant"),
                    op.get("timestamp"),
                    endpoint=op.get("endpoint", "*"),
                )
            else:
                raise RateLimitError(f"unsupported op: {kind!r}")
            results.append({"op": kind, **out})

        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:  # noqa: BLE001 - report every case failure
        return {"name": name, "valid": False, "error": str(exc), "results": []}

