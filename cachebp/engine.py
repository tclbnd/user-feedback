"""Prefix cache cost simulation for multi-turn inference sessions."""
TTL_SECONDS = {"5m": 300, "1h": 3600}
PRICING_DEFAULTS = {"write_5m": 1.25, "write_1h": 2.0, "read": 0.1}


class PlanError(ValueError):
    """Input document does not follow the case schema."""


def load_pricing(raw):
    if not isinstance(raw, dict) or not raw.get("base_per_mtok"):
        raise PlanError("pricing.base_per_mtok is required")
    price = dict(PRICING_DEFAULTS)
    for key, value in raw.items():
        if value is not None:
            price[key] = float(value)
    return price


def load_turns(raw):
    if not isinstance(raw, list) or not raw:
        raise PlanError("turns must be a non-empty list")
    for i, turn in enumerate(raw):
        if not isinstance(turn, dict) or not turn.get("blocks"):
            raise PlanError(f"turns[{i}] needs blocks")
        for block in turn["blocks"]:
            if "id" not in block or "tokens" not in block:
                raise PlanError(f"turns[{i}] has a block without id or tokens")
    return raw


def prefix_tokens(blocks, end):
    return sum(b["tokens"] for b in blocks[:end + 1])


def pick_breakpoint(ids, breakpoints):
    """Return (position, ttl) of the furthest breakpoint present in this turn."""
    found = [(ids.index(bp["block"]), bp.get("ttl", "5m")) for bp in breakpoints if bp.get("block") in ids]
    return max(found) if found else None


def turn_cost(price, row):
    weighted = (row["uncached_tokens"] + row["write_5m_tokens"] * price["write_5m"]
                + row["write_1h_tokens"] * price["write_1h"] + row["read_tokens"] * price["read"])
    return round(weighted * price["base_per_mtok"] / 1e6, 6)


def simulate(turns, price, layout=None):
    """Bill each turn against the prefix that ends at its last breakpoint."""
    cache, rows = {}, []
    for i, turn in enumerate(turns):
        blocks = turn["blocks"]
        ids = [b["id"] for b in blocks]
        total = prefix_tokens(blocks, len(blocks) - 1)
        row = {"at": turn["at"], "hit_block": None, "read_tokens": 0, "write_5m_tokens": 0,
               "write_1h_tokens": 0, "uncached_tokens": total, "cost": 0.0}
        bps = layout[i] if layout is not None else turn.get("breakpoints", [])
        chosen = pick_breakpoint(ids, bps)
        if chosen is not None:
            pos, ttl = chosen
            key = tuple(ids[:pos + 1])
            prefix = prefix_tokens(blocks, pos)
            entry = cache.get(key)
            if entry is not None and turn["at"] - entry[0] < TTL_SECONDS[entry[1]]:
                row["hit_block"] = ids[pos]
                row["read_tokens"] = prefix
            else:
                row["write_1h_tokens" if ttl == "1h" else "write_5m_tokens"] = prefix
                cache[key] = (turn["at"], ttl)
            row["uncached_tokens"] = total - prefix
        row["cost"] = turn_cost(price, row)
        rows.append(row)
    return rows


def summarize(rows):
    fields = ("read_tokens", "write_5m_tokens", "write_1h_tokens", "uncached_tokens")
    totals = {f: sum(r[f] for r in rows) for f in fields}
    totals["cost"] = round(sum(r["cost"] for r in rows), 6)
    return totals


def best_plan(turns, price, plan, baseline):
    """Try every single candidate with every tier and keep the cheapest one."""
    best, evaluated = None, 0
    for block in plan.get("candidates", []):
        for ttl in plan.get("ttls", ["5m", "1h"]):
            layout = [[{"block": block, "ttl": ttl}]] * len(turns)
            total = summarize(simulate(turns, price, layout))["cost"]
            evaluated += 1
            if best is None or total < best[0]:
                best = (total, [{"block": block, "ttl": ttl}])
    if best is None:
        best = (baseline, [])
    return {"breakpoints": best[1], "total_cost": best[0], "baseline_cost": baseline,
            "saving": round(baseline - best[0], 6), "evaluated": evaluated}


def evaluate_case(case):
    if not isinstance(case, dict) or not case.get("name"):
        raise PlanError("case needs a non-empty name")
    price = load_pricing(case.get("pricing"))
    turns = load_turns(case.get("turns"))
    rows = simulate(turns, price)
    totals = summarize(rows)
    plan = None
    if case.get("plan"):
        plan = best_plan(turns, price, case["plan"], totals["cost"])
    return {"name": case["name"], "valid": True, "error": None, "turns": rows, "totals": totals, "plan": plan}
