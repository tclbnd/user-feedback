"""Prefix cache cost simulation for multi-turn inference sessions.

Cache freshness follows RFC 9111 section 4.2: a stored response is fresh
while ``age < freshness_lifetime``.  Here the lifetime is the TTL (5m/1h) of
the tier that wrote the entry; a read hit renews the entry for that same
lifetime.  Cache keys are content-addressed prefix chains so a changed block
invalidates every prefix that contains it.
"""
from itertools import combinations, product
from decimal import Decimal, ROUND_HALF_UP

TTL_SECONDS = {"5m": 300, "1h": 3600}
PRICING_DEFAULTS = {"write_5m": 1.25, "write_1h": 2.0, "read": 0.1}
DEFAULT_MIN_CACHEABLE = 1024
DEFAULT_LOOKBACK = 20
DEFAULT_MAX_BREAKPOINTS = 4
MAX_BREAKPOINTS_LIMIT = 4
MAX_CANDIDATES = 10
Q6 = Decimal("0.000001")
TOKEN_FIELDS = ("read_tokens", "write_5m_tokens", "write_1h_tokens", "uncached_tokens")


class PlanError(ValueError):
    """Input document does not follow the case schema."""


def _pos_int(value, label):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise PlanError(label + " must be a positive integer")
    return value


def _nonneg_number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise PlanError(label + " must be a non-negative number")
    return value


def load_pricing(raw):
    if not isinstance(raw, dict) or not raw.get("base_per_mtok"):
        raise PlanError("pricing.base_per_mtok is required")
    base = raw["base_per_mtok"]
    if isinstance(base, bool) or not isinstance(base, (int, float)) or base <= 0:
        raise PlanError("pricing.base_per_mtok must be a positive number")
    price = dict(PRICING_DEFAULTS)
    for key, value in raw.items():
        if key == "base_per_mtok":
            price[key] = value
        elif key in PRICING_DEFAULTS:
            if value is not None:
                price[key] = _nonneg_number(value, "pricing." + key)
        else:
            raise PlanError("unknown pricing field: " + key)
    return price


def load_min_cacheable(case):
    if case.get("min_cacheable") is None:
        return DEFAULT_MIN_CACHEABLE
    return _pos_int(case["min_cacheable"], "min_cacheable")


def load_lookback(case):
    if case.get("lookback") is None:
        return DEFAULT_LOOKBACK
    return _pos_int(case["lookback"], "lookback")


def load_turns(raw):
    if not isinstance(raw, list) or not raw:
        raise PlanError("turns must be a non-empty list")
    prev_at = None
    for i, turn in enumerate(raw):
        if not isinstance(turn, dict) or not turn.get("blocks"):
            raise PlanError("turns[" + str(i) + "] needs blocks")
        at = turn.get("at", 0)
        if isinstance(at, bool) or not isinstance(at, int) or at < 0:
            raise PlanError("turns[" + str(i) + "].at must be a non-negative integer second")
        if prev_at is not None and at < prev_at:
            raise PlanError("turns[" + str(i) + "].at must be monotonic non-decreasing")
        prev_at = at
        ids = set()
        for j, block in enumerate(turn["blocks"]):
            if not isinstance(block, dict) or "id" not in block or "tokens" not in block:
                raise PlanError("turns[" + str(i) + "].blocks[" + str(j) + "] needs id and tokens")
            _pos_int(block["tokens"], "turns[" + str(i) + "].blocks[" + str(j) + "].tokens")
            if not isinstance(block["id"], str) or not block["id"]:
                raise PlanError("turns[" + str(i) + "].blocks[" + str(j) + "].id must be a non-empty string")
            if block["id"] in ids:
                raise PlanError("turns[" + str(i) + "] has duplicate block id " + str(block["id"]))
            ids.add(block["id"])
            has_hash = block.get("hash") is not None
            has_text = block.get("text") is not None
            if not (has_hash ^ has_text):
                raise PlanError(
                    "turns[" + str(i) + "].blocks[" + str(j) + "] must provide exactly one of hash or text")
        bps = turn.get("breakpoints")
        if bps is None:
            turn["breakpoints"] = []
            bps = []
        if not isinstance(bps, list) or len(bps) > MAX_BREAKPOINTS_LIMIT:
            raise PlanError("turns[" + str(i) + "] allows at most " + str(MAX_BREAKPOINTS_LIMIT) + " breakpoints")
        seen = set()
        positions = []
        for bp in bps:
            if not isinstance(bp, dict) or bp.get("block") not in ids or bp.get("ttl") not in TTL_SECONDS:
                raise PlanError("turns[" + str(i) + "] has an invalid breakpoint")
            if bp["block"] in seen:
                raise PlanError("turns[" + str(i) + "] has duplicate breakpoint " + str(bp["block"]))
            seen.add(bp["block"])
            positions.append(
                (next(j for j, b in enumerate(turn["blocks"]) if b["id"] == bp["block"]),
                 bp["ttl"]))
        # Ordering is judged by block position, not by how the list was typed:
        # in block order a 1h breakpoint must not sit after a 5m breakpoint.
        positions.sort()
        seen_5m = False
        for _, ttl in positions:
            if ttl == "5m":
                seen_5m = True
            elif seen_5m:
                raise PlanError("turns[" + str(i) + "]: a 1h breakpoint cannot follow a 5m breakpoint")
    return raw


def load_plan(raw, turns):
    if not isinstance(raw, dict):
        raise PlanError("plan must be an object")
    candidates = raw.get("candidates")
    if not isinstance(candidates, list) or not candidates or len(candidates) > MAX_CANDIDATES:
        raise PlanError("plan.candidates must be 1.." + str(MAX_CANDIDATES) + " block ids")
    if len(set(candidates)) != len(candidates):
        raise PlanError("plan.candidates must be distinct")
    known = {b["id"] for turn in turns for b in turn["blocks"]}
    for block in candidates:
        if not isinstance(block, str) or block not in known:
            raise PlanError("plan candidate " + repr(block) + " never appears in a turn")
    max_bp = raw.get("max_breakpoints", DEFAULT_MAX_BREAKPOINTS)
    _pos_int(max_bp, "plan.max_breakpoints")
    if max_bp > MAX_BREAKPOINTS_LIMIT:
        raise PlanError("plan.max_breakpoints cannot exceed " + str(MAX_BREAKPOINTS_LIMIT))
    ttls = raw.get("ttls", list(TTL_SECONDS))
    if not isinstance(ttls, list) or not ttls or any(t not in TTL_SECONDS for t in ttls):
        raise PlanError("plan.ttls must be a non-empty subset of 5m / 1h")
    if len(set(ttls)) != len(ttls):
        raise PlanError("plan.ttls must be distinct")
    return {"candidates": candidates, "max_breakpoints": max_bp, "ttls": ttls}


def content_chains(blocks):
    """Cache key for the prefix ending at every block: a content hash chain."""
    chains, chain = [], []
    for block in blocks:
        if block.get("hash") is not None:
            chain = chain + [("hash", block["hash"])]
        else:
            chain = chain + [("text", block["text"])]
        chains.append(tuple(chain))
    return chains


def prefix_tokens(blocks, end):
    return sum(b["tokens"] for b in blocks[:end + 1])


def ordered_breakpoints(blocks, breakpoints, lookback):
    """Breakpoints that exist in this turn and lie inside the lookback window."""
    ids = [b["id"] for b in blocks]
    window_start = len(blocks) - lookback
    out = []
    for bp in breakpoints:
        if bp["block"] not in ids:
            continue
        pos = ids.index(bp["block"])
        if pos >= window_start:
            out.append((pos, bp["ttl"]))
    out.sort()
    return out


def is_fresh(entry, now):
    """RFC 9111 4.2: fresh while age (now - stored_at) is below the lifetime."""
    stored_at, ttl = entry
    return now - stored_at < TTL_SECONDS[ttl]


def simulate(turns, price, layout=None, min_cacheable=DEFAULT_MIN_CACHEABLE,
             lookback=DEFAULT_LOOKBACK):
    """Replay every turn against the prefix-cache, billing reads and tiered writes."""
    cache, rows = {}, []
    for i, turn in enumerate(turns):
        blocks = turn["blocks"]
        now = turn["at"]
        total = prefix_tokens(blocks, len(blocks) - 1)
        chains = content_chains(blocks)
        bps = layout[i] if layout is not None else turn.get("breakpoints", [])
        active = ordered_breakpoints(blocks, bps, lookback)

        row = {"at": now, "hit_block": None, "read_tokens": 0, "write_5m_tokens": 0,
               "write_1h_tokens": 0, "uncached_tokens": total, "cost": Decimal("0"),
               "_cost_exact": Decimal("0")}

        # Read phase: the furthest fresh prefix in the lookback window wins,
        # and the hit renews the entry for the lifetime of its writing tier.
        read_pos = -1
        for pos, _ttl in reversed(active):
            entry = cache.get(chains[pos])
            if entry is not None and is_fresh(entry, now):
                read_pos = pos
                row["hit_block"] = blocks[pos]["id"]
                row["read_tokens"] = prefix_tokens(blocks, pos)
                row["uncached_tokens"] = total - row["read_tokens"]
                cache[chains[pos]] = (now, entry[1])
                break

        # Write phase: each later breakpoint writes only the incremental
        # tokens after the last covered position; sub-threshold prefixes
        # stay uncached and do not advance the coverage.
        covered = read_pos
        for pos, ttl in active:
            if pos <= covered:
                continue
            prefix = prefix_tokens(blocks, pos)
            if prefix < min_cacheable:
                continue
            delta = prefix - (prefix_tokens(blocks, covered) if covered >= 0 else 0)
            entry = cache.get(chains[pos])
            if entry is not None and is_fresh(entry, now):
                # Another breakpoint already produced a fresh entry here.
                covered = pos
                row["uncached_tokens"] = total - prefix
                continue
            row["write_1h_tokens" if ttl == "1h" else "write_5m_tokens"] += delta
            cache[chains[pos]] = (now, ttl)
            covered = pos
            row["uncached_tokens"] = total - prefix

        exact = turn_amount(price, row, quantize=False)
        row["_cost_exact"] = exact
        row["cost"] = exact.quantize(Q6, rounding=ROUND_HALF_UP)
        rows.append(row)
    return rows


def turn_amount(price, row, quantize=True):
    """Exact weighted amount for one turn, rounded half-up to 6 decimals."""
    weighted = (Decimal(row["uncached_tokens"])
                + Decimal(row["write_5m_tokens"]) * Decimal(str(price["write_5m"]))
                + Decimal(row["write_1h_tokens"]) * Decimal(str(price["write_1h"]))
                + Decimal(row["read_tokens"]) * Decimal(str(price["read"])))
    amount = weighted * Decimal(str(price["base_per_mtok"])) / Decimal(1_000_000)
    return amount.quantize(Q6, rounding=ROUND_HALF_UP) if quantize else amount


def summarize(rows):
    totals = {f: sum(r[f] for r in rows) for f in TOKEN_FIELDS}
    # Sum the exact per-turn amounts first, round only the grand total.
    totals["cost"] = sum((r["_cost_exact"] for r in rows), Decimal("0")).quantize(
        Q6, rounding=ROUND_HALF_UP)
    return totals


def _ttl_sequence_ok(ttls):
    """A 1h tier may not appear before a 5m tier (tier-ordering violation)."""
    seen_5m = False
    for ttl in ttls:
        if ttl == "5m":
            seen_5m = True
        elif seen_5m:
            return False
    return True


def combo_key(indices_ttls, candidates):
    """Tie-break key: fewer breakpoints, fewer 1h, then lexicographic
    (candidate index, tier 5m first) sequence."""
    seq = tuple((idx, 0 if ttl == "5m" else 1) for idx, ttl in indices_ttls)
    return (len(seq), sum(1 for _, ttl in indices_ttls if ttl == "1h"), seq)


def build_layout(turns, choices, candidates):
    layout = []
    chosen = [(candidates[idx], ttl) for idx, ttl in choices]
    for turn in turns:
        ids = {b["id"] for b in turn["blocks"]}
        layout.append([{"block": block, "ttl": ttl} for block, ttl in chosen
                       if block in ids])
    return layout


def best_plan(turns, price, plan, baseline, min_cacheable=DEFAULT_MIN_CACHEABLE,
              lookback=DEFAULT_LOOKBACK):
    """Enumerate 0..max breakpoint candidate/tier combos from an empty cache."""
    candidates, max_bp, ttls = plan["candidates"], plan["max_breakpoints"], plan["ttls"]
    best, evaluated = None, 0
    for size in range(0, min(max_bp, len(candidates)) + 1):
        for idxs in combinations(range(len(candidates)), size):
            ttl_choices = product(ttls, repeat=size) if size else [()]
            for pick_ttls in ttl_choices:
                choices = tuple(zip(idxs, pick_ttls))
                if not _ttl_sequence_ok(pick_ttls):
                    continue
                layout = build_layout(turns, choices, candidates)
                total = summarize(simulate(
                    turns, price, layout, min_cacheable, lookback))["cost"]
                evaluated += 1
                key = combo_key(choices, candidates)
                if best is None or total < best[0] or (total == best[0] and key < best[1]):
                    best = (total, key, [{"block": candidates[idx], "ttl": ttl}
                                         for idx, ttl in choices])
    total_cost = best[0]
    return {"breakpoints": best[2], "total_cost": total_cost,
            "baseline_cost": baseline,
            "saving": (baseline - total_cost).quantize(Q6, rounding=ROUND_HALF_UP),
            "evaluated": evaluated}


def evaluate_case(case):
    if not isinstance(case, dict) or not case.get("name"):
        raise PlanError("case needs a non-empty name")
    price = load_pricing(case.get("pricing"))
    turns = load_turns(case.get("turns"))
    min_cacheable = load_min_cacheable(case)
    lookback = load_lookback(case)
    rows = simulate(turns, price, None, min_cacheable, lookback)
    totals = summarize(rows)
    plan = None
    if case.get("plan"):
        plan_spec = load_plan(case["plan"], turns)
        plan = best_plan(turns, price, plan_spec, totals["cost"], min_cacheable, lookback)
    return {"name": case["name"], "valid": True, "error": None,
            "turns": _jsonable(rows), "totals": _jsonable(totals),
            "plan": _jsonable(plan) if plan is not None else None}


def _jsonable(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items() if not k.startswith("_")}
    return value
