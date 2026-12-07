"""Multi-task model merging engine (task arithmetic prototype)."""

METHODS = ("linear",)


def out(x):
    x = round(float(x), 6)
    return 0.0 if x == 0 else x


def check(job):
    if job.get("method") not in METHODS:
        return "BAD_METHOD"
    models = job.get("models")
    if not isinstance(models, list) or not models:
        return "BAD_MODELS"
    base = job.get("base")
    if not isinstance(base, dict) or not base:
        return "BAD_SHAPE"
    for m in models:
        params = m.get("params")
        if not isinstance(params, dict) or set(params) != set(base):
            return "BAD_SHAPE"
        if any(len(params[k]) != len(base[k]) for k in base):
            return "BAD_SHAPE"
    return None


def run_job(job):
    base, models = job["base"], job["models"]
    scale = job.get("lambda", 1)
    params, stats, contrib = {}, {}, [0.0] * len(models)
    for layer, b in base.items():
        deltas = [[x - y for x, y in zip(m["params"][layer], b)] for m in models]
        merged = [0.0] * len(b)
        for k, (m, d) in enumerate(zip(models, deltas)):
            for i, x in enumerate(d):
                merged[i] += m["weight"] * x
                contrib[k] += abs(m["weight"] * x)
        params[layer] = [out(y + scale * d) for y, d in zip(b, merged)]
        kept = sum(1 for d in deltas for x in d if x != 0)
        conflict = sum(1 for i in range(len(b))
                       if any(d[i] > 0 for d in deltas) and any(d[i] < 0 for d in deltas))
        stats[layer] = {"kept": out(kept / (len(models) * len(b))), "conflict": out(conflict / len(b))}
    total = sum(contrib)
    shares = {m["name"]: (out(c / total) if total else 0.0) for m, c in zip(models, contrib)}
    return {"params": params, "stats": stats, "contrib": shares}


def evaluate(fixture):
    if not isinstance(fixture, dict) or not isinstance(fixture.get("jobs"), list):
        raise ValueError("fixture must be {jobs:[...]}")
    rows = []
    for job in fixture["jobs"]:
        code = check(job)
        rows.append({"id": job["id"], "error": {"code": code}} if code else {"id": job["id"], **run_job(job)})
    failed = sum("error" in r for r in rows)
    return {"jobs": rows, "ok": len(rows) - failed, "failed": failed}
