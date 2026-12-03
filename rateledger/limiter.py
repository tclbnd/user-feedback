"""Basic floating-point rate-limit ledger prototype."""
import math
from .rfc3339 import RateLimitError, parse_rfc3339


class RateLedger:
    def __init__(self, tiers, tenants):
        self.tiers, self.tenants, self.states = tiers or {}, tenants or {}, {}

    def _rules_for(self, tenant, endpoint):
        tinfo = self.tenants.get(tenant)
        if tinfo is None:
            raise RateLimitError(f"unknown tenant: {tenant!r}")
        tier_name = tinfo if isinstance(tinfo, str) else tinfo["tier"]
        rules = list(self.tiers[tier_name]["rules"])
        if isinstance(tinfo, dict) and tinfo.get("rules"):
            rules.extend(tinfo["rules"])
        return [r for r in rules if "*" in r.get("endpoints", ["*"]) or endpoint in r.get("endpoints", ["*"])]

    def _get_state(self, tenant, rule):
        key = (tenant, rule["id"])
        if key not in self.states:
            self.states[key] = {"tokens": float(rule["capacity"]), "last_ms": None} if rule["type"] == "token_bucket" else {"log": []}
        return self.states[key]

    def _headers(self, dims, retry_after_sec):
        hdrs = {
            "RateLimit": ", ".join(f'"{d["rule_id"]}";r={d["remaining"]};t={d["reset_sec"]}' for d in dims),
            "RateLimit-Policy": ", ".join(f'"{d["rule_id"]}";q={d["limit"]};w={d["policy_w_sec"]}' for d in dims),
        }
        if retry_after_sec is not None and retry_after_sec > 0:
            hdrs["Retry-After"] = str(retry_after_sec)
        return dict(sorted(hdrs.items()))

    def check(self, tenant, timestamp, cost=1, endpoint="*"):
        now_ms = parse_rfc3339(timestamp)["epoch_ms"]
        dims, violated, waits = [], [], []
        for rule in self._rules_for(tenant, endpoint):
            st = self._get_state(tenant, rule)
            if rule["type"] == "token_bucket":
                rate = rule["refill_tokens"] / rule["refill_ms"]
                if st["last_ms"] is not None:
                    st["tokens"] = min(float(rule["capacity"]), st["tokens"] + (now_ms - st["last_ms"]) * rate)
                st["last_ms"] = now_ms
                ok = st["tokens"] >= cost
                if ok:
                    st["tokens"] -= cost
                else:
                    violated.append(rule["id"])
                    waits.append(int(math.ceil((cost - st["tokens"]) / rate)))
                reset_ms = int(math.ceil((rule["capacity"] - st["tokens"]) / rate)) if st["tokens"] < rule["capacity"] else 0
                dims.append({
                    "rule_id": rule["id"], "type": "token_bucket", "limit": rule["capacity"],
                    "remaining": int(st["tokens"]), "remaining_micro": int(st["tokens"] * 1_000_000),
                    "reset_ms": reset_ms, "reset_sec": (reset_ms + 999) // 1000,
                    "policy_w_sec": (rule["refill_ms"] + 999) // 1000, "allowed": ok,
                })
            else:
                st["log"] = [(t, c) for t, c in st["log"] if t >= now_ms - rule["window_ms"]]
                used = sum(c for _, c in st["log"])
                ok = used + cost <= rule["limit"]
                if ok:
                    st["log"].append((now_ms, cost))
                    used += cost
                else:
                    violated.append(rule["id"])
                    waits.append(max(1, (st["log"][0][0] + rule["window_ms"]) - now_ms) if st["log"] else 1)
                reset_ms = (st["log"][0][0] + rule["window_ms"]) - now_ms if st["log"] else 0
                dims.append({
                    "rule_id": rule["id"], "type": "sliding_window", "limit": rule["limit"],
                    "remaining": max(0, rule["limit"] - used), "reset_ms": reset_ms,
                    "reset_sec": (reset_ms + 999) // 1000, "policy_w_sec": (rule["window_ms"] + 999) // 1000, "allowed": ok,
                })
        allowed = not violated
        ra_ms = 0 if allowed else max(waits)
        ra_sec = 0 if allowed else (ra_ms + 999) // 1000
        return {
            "tenant": tenant, "endpoint": endpoint, "epoch_ms": now_ms, "allowed": allowed,
            "status": 200 if allowed else 429, "retry_after_ms": ra_ms, "retry_after_sec": ra_sec,
            "violated_rules": violated, "dimensions": [{k: v for k, v in d.items() if k != "policy_w_sec"} for d in dims],
            "headers": self._headers(dims, None if allowed else ra_sec),
        }

    def inspect(self, tenant, timestamp, endpoint="*"):
        res = self.check(tenant, timestamp, cost=0, endpoint=endpoint)
        return {"tenant": tenant, "endpoint": endpoint, "epoch_ms": res["epoch_ms"],
                "dimensions": [{k: v for k, v in d.items() if k != "allowed"} for d in res["dimensions"]], "headers": res["headers"]}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise RateLimitError("case must be an object with an operations list")
        ledger, results = RateLedger(case.get("tiers"), case.get("tenants")), []
        for op in case["operations"]:
            k = op.get("op")
            if k == "parse_time":
                out = parse_rfc3339(op.get("timestamp"))
            elif k == "check":
                out = ledger.check(op.get("tenant"), op.get("timestamp"), cost=op.get("cost", 1), endpoint=op.get("endpoint", "*"))
            elif k == "inspect":
                out = ledger.inspect(op.get("tenant"), op.get("timestamp"), endpoint=op.get("endpoint", "*"))
            else:
                raise RateLimitError(f"unsupported op: {k!r}")
            results.append({"op": k, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
