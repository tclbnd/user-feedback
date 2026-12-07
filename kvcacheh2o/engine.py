"""Cache eviction replay for long-context decoding.

Scheduler (StreamingLLM attention sinks + H2O heavy hitters + recent window):

* ``sink_size`` initial tokens are attention sinks and are never evicted.
* the newest ``recent_size`` original positions form the rolling recent window
  and are never evicted while they stay in that window.
* the remaining ``hh_size`` slots are the heavy-hitter budget; cumulative
  attention scores decide which middle tokens survive.  Whenever a shared
  key/value head's cache exceeds ``sink_size + hh_size + recent_size`` slots,
  the victim is the middle token with the smallest ``(cumulative_score, pos)``.

Several query heads share one key/value head: their per-step attention rows are
aggregated with ``aggregate="sum"`` (default) or ``"mean"`` before updating the
shared decayed cumulative score table.  ``decay`` (0 < decay <= 1, default 1)
multiplies every standing score by ``decay`` before the new step's attention is
folded in, i.e. ``S_t[p] = decay * S_{t-1}[p] + A_t[p]``.

``retained_mass`` is the mean over the group's raw query-head rows of the mass
each row places on the step's post-eviction retained cache.  With
``rolling_positions`` the reported query position is the query token's
0-based index inside the retained cache instead of its original position.
"""

import math

REQUIRED = ("num_heads", "num_kv_heads", "sink_size", "hh_size", "recent_size", "steps")

INVALID_FIXTURE = "INVALID_FIXTURE"
INVALID_BUDGET = "INVALID_BUDGET"
HEAD_MISMATCH = "HEAD_MISMATCH"
ATTN_NOT_NORMALIZED = "ATTN_NOT_NORMALIZED"
SEQ_OUT_OF_RANGE = "SEQ_OUT_OF_RANGE"
INVALID_DECAY = "INVALID_DECAY"

NORM_TOLERANCE = 1e-6
FLOAT_DIGITS = 6


class _ValidationError(Exception):
    """Raised with one of the documented error codes."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _validate(doc):
    """Validate the fixture and return the normalized replay configuration."""
    if not isinstance(doc, dict) or any(key not in doc for key in REQUIRED):
        raise _ValidationError(INVALID_FIXTURE)

    num_heads = doc["num_heads"]
    num_kv_heads = doc["num_kv_heads"]
    sink_size = doc["sink_size"]
    hh_size = doc["hh_size"]
    recent_size = doc["recent_size"]
    steps = doc["steps"]

    # --- three-segment budget -------------------------------------------
    for value in (sink_size, hh_size, recent_size):
        if not _is_int(value) or value < 0:
            raise _ValidationError(INVALID_BUDGET)
    budget = sink_size + hh_size + recent_size
    if budget <= 0:
        raise _ValidationError(INVALID_BUDGET)
    if "budget" in doc:
        declared = doc["budget"]
        if not _is_int(declared) or declared != budget:
            raise _ValidationError(INVALID_BUDGET)

    # --- query / kv head layout ----------------------------------------
    if not _is_int(num_heads) or num_heads <= 0:
        raise _ValidationError(HEAD_MISMATCH)
    if not _is_int(num_kv_heads) or num_kv_heads <= 0:
        raise _ValidationError(HEAD_MISMATCH)
    if num_heads < num_kv_heads or num_heads % num_kv_heads != 0:
        raise _ValidationError(HEAD_MISMATCH)
    group = num_heads // num_kv_heads

    # --- optional scalars -----------------------------------------------
    decay = doc.get("decay", 1)
    if not _is_finite_number(decay) or not (0.0 < float(decay) <= 1.0):
        raise _ValidationError(INVALID_DECAY)
    aggregate = doc.get("aggregate", "sum")
    if aggregate not in ("sum", "mean"):
        raise _ValidationError(INVALID_FIXTURE)
    rolling_positions = doc.get("rolling_positions", False)
    if not isinstance(rolling_positions, bool):
        raise _ValidationError(INVALID_FIXTURE)

    if not isinstance(steps, list):
        raise _ValidationError(INVALID_FIXTURE)

    # --- per-step attention rows ----------------------------------------
    for t, step in enumerate(steps):
        if not isinstance(step, dict) or not isinstance(step.get("attn"), list):
            raise _ValidationError(INVALID_FIXTURE)
        attn = step["attn"]
        if len(attn) != num_heads:
            raise _ValidationError(HEAD_MISMATCH)
        for row in attn:
            if not isinstance(row, list) or len(row) != t + 1:
                # Row t must cover exactly original positions 0..t.
                raise _ValidationError(SEQ_OUT_OF_RANGE)
            total = 0.0
            for value in row:
                if not _is_finite_number(value) or value < 0:
                    raise _ValidationError(ATTN_NOT_NORMALIZED)
                total += value
            if abs(total - 1.0) > NORM_TOLERANCE:
                raise _ValidationError(ATTN_NOT_NORMALIZED)

    return {
        "num_heads": num_heads,
        "num_kv_heads": num_kv_heads,
        "group": group,
        "sink_size": sink_size,
        "hh_size": hh_size,
        "recent_size": recent_size,
        "budget": budget,
        "decay": float(decay),
        "aggregate": aggregate,
        "rolling_positions": rolling_positions,
        "steps": steps,
    }


def _aggregate_rows(rows, t, aggregate, group):
    """Combine the group's raw attention rows into one signal per position."""
    combined = [0.0] * (t + 1)
    for row in rows:
        for pos, value in enumerate(row):
            combined[pos] += value
    if aggregate == "mean":
        scale = 1.0 / group
        combined = [value * scale for value in combined]
    return combined


def _replay(cfg):
    num_kv_heads = cfg["num_kv_heads"]
    group = cfg["group"]
    sink_size = cfg["sink_size"]
    recent_size = cfg["recent_size"]
    budget = cfg["budget"]
    decay = cfg["decay"]
    aggregate = cfg["aggregate"]
    rolling_positions = cfg["rolling_positions"]
    steps = cfg["steps"]

    # One cumulative decayed score table per key/value head.
    scores = [{} for _ in range(num_kv_heads)]
    report_steps = []
    retained_masses = []
    evicted_total = 0

    for t, step in enumerate(steps):
        attn = step["attn"]
        head_reports = []

        for kv_head in range(num_kv_heads):
            first = kv_head * group
            group_rows = attn[first:first + group]
            signal = _aggregate_rows(group_rows, t, aggregate, group)

            table = scores[kv_head]

            # Decay the standing cumulative scores before adding this step.
            if decay != 1.0:
                for pos in table:
                    table[pos] *= decay

            # Fold this step's aggregated attention.  Entries for positions
            # already evicted have no slot; the new token t starts at its own
            # current-step attention.
            for pos in range(t + 1):
                if pos == t or pos in table:
                    table[pos] = table.get(pos, 0.0) + signal[pos]

            evicted = []
            if len(table) > budget:
                # Middle segment = positions after the sinks and before the
                # recent window.  The just-appended query slot is never a
                # victim in the same step (it is already inside the recent
                # window whenever recent_size >= 1).
                recent_start = t - recent_size + 1
                candidates = [
                    pos for pos in table
                    if pos >= sink_size and pos < recent_start and pos != t
                ]
                if candidates:
                    victim = min(candidates, key=lambda pos: (table[pos], pos))
                    del table[victim]
                    evicted.append(victim)
                    evicted_total += 1

            retained = sorted(table)

            # Diagnostic: mean raw-row attention mass on the retained cache.
            mass_total = 0.0
            for row in group_rows:
                mass_total += sum(row[pos] for pos in retained)
            retained_mass = mass_total / group
            retained_masses.append(retained_mass)

            if rolling_positions:
                # 0-based ordinal of query token t inside the retained cache.
                query_pos = retained.index(t) if t in table else t
            else:
                query_pos = t

            head_reports.append({
                "kv_head": kv_head,
                "retained": retained,
                "evicted": sorted(evicted),
                "retained_mass": round(retained_mass, FLOAT_DIGITS),
                "query_pos": query_pos,
            })

        report_steps.append({"step": t, "heads": head_reports})

    final = [
        {
            "kv_head": kv_head,
            "retained": sorted(table),
            "scores": [round(table[pos], FLOAT_DIGITS) for pos in sorted(table)],
        }
        for kv_head, table in enumerate(scores)
    ]

    if retained_masses:
        mean_mass = round(sum(retained_masses) / len(retained_masses), FLOAT_DIGITS)
        min_mass = round(min(retained_masses), FLOAT_DIGITS)
    else:
        mean_mass = 0.0
        min_mass = 0.0

    summary = {
        "steps": len(steps),
        "budget": budget,
        "evicted_total": evicted_total,
        "mean_retained_mass": mean_mass,
        "min_retained_mass": min_mass,
    }

    return {"valid": True, "error": None, "steps": report_steps,
            "final": final, "summary": summary}


def run(doc):
    """Validate and replay a fixture document; always return a report dict."""
    try:
        cfg = _validate(doc)
        return _replay(cfg)
    except _ValidationError as exc:
        return {"valid": False, "error": exc.code}
    except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError,
            OverflowError, ArithmeticError):
        return {"valid": False, "error": INVALID_FIXTURE}
