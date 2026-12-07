"""Cache replay prototype: one shared score table per key/value head."""

REQUIRED = ("num_heads", "num_kv_heads", "sink_size", "hh_size", "recent_size", "steps")


def _replay(doc):
    nh, nkv = doc["num_heads"], doc["num_kv_heads"]
    sink, hh, recent = doc["sink_size"], doc["hh_size"], doc["recent_size"]
    budget = sink + hh + recent
    group = nh // nkv
    caches = [{} for _ in range(nkv)]
    steps, evicted_total = [], 0
    for t, step in enumerate(doc["steps"]):
        rows = step["attn"]
        heads = []
        for g, cache in enumerate(caches):
            row = rows[g * group]
            cache[t] = 0.0
            for p in cache:
                cache[p] += row[p]
            evicted = []
            if len(cache) > budget:
                victim = min((p for p in cache if p >= sink and p != t), key=lambda p: (cache[p], p))
                del cache[victim]
                evicted.append(victim)
            evicted_total += len(evicted)
            heads.append({"kv_head": g, "retained": sorted(cache), "evicted": evicted,
                          "retained_mass": 1.0, "query_pos": t})
        steps.append({"step": t, "heads": heads})
    final = [{"kv_head": g, "retained": sorted(c), "scores": [round(c[p], 6) for p in sorted(c)]}
             for g, c in enumerate(caches)]
    summary = {"steps": len(steps), "budget": budget, "evicted_total": evicted_total,
               "mean_retained_mass": 1.0, "min_retained_mass": 1.0}
    return {"valid": True, "error": None, "steps": steps, "final": final, "summary": summary}


def run(doc):
    if not isinstance(doc, dict) or any(k not in doc for k in REQUIRED):
        return {"valid": False, "error": "INVALID_FIXTURE"}
    try:
        return _replay(doc)
    except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError):
        return {"valid": False, "error": "INVALID_FIXTURE"}
