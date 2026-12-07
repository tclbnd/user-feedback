"""Multi-task model merging engine.

Implements plain linear task-arithmetic merging plus the three additional
strategies required by the project contract:

* TIES-Merging (Yadav et al., NeurIPS 2023): trim, elect sign, disjoint merge.
* DARE (Yu et al., ICML 2024): random drop + rescale, either with a linear
  merge (``dare_linear``) or followed by the TIES sign vote (``dare_ties``).
* SLERP (Shoemake 1985): spherical interpolation between the base and one
  checkpoint, with a linear-interpolation fallback for near-parallel vectors.

Only the Python standard library is used.
"""

import math
from decimal import Decimal, localcontext

METHODS = ("linear", "ties", "dare_linear", "dare_ties", "slerp")
DARE_METHODS = ("dare_linear", "dare_ties")
SLERP_PARALLEL_EPS = 0.9995


def out(x):
    x = round(float(x), 6)
    return 0.0 if x == 0 else x


def _is_number(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _finite(x):
    return _is_number(x) and math.isfinite(x)


def check(job):
    """Validate one job; return the first applicable error code or None."""
    if not isinstance(job, dict) or job.get("method") not in METHODS:
        return "BAD_METHOD"
    method = job["method"]

    models = job.get("models")
    if not isinstance(models, list) or not models:
        return "BAD_MODELS"
    if any(not isinstance(m, dict) for m in models):
        return "BAD_MODELS"
    names = [m.get("name") for m in models]
    if any(not isinstance(n, str) or not n for n in names) or len(set(names)) != len(names):
        return "BAD_MODELS"

    for m in models:
        if not _finite(m.get("weight")) or m["weight"] <= 0:
            return "BAD_WEIGHT"

    if method == "ties":
        density = job.get("density")
        if not _finite(density) or not (0 < density <= 1):
            return "BAD_DENSITY"

    if method in DARE_METHODS:
        drop_rate = job.get("drop_rate")
        if not _finite(drop_rate) or not (0 <= drop_rate < 1):
            return "BAD_DROP_RATE"

    if method == "slerp":
        if len(models) != 1:
            return "BAD_MODELS"
        t = job.get("t")
        if not _finite(t) or not (0 <= t <= 1):
            return "BAD_T"

    base = job.get("base")
    if not isinstance(base, dict) or not base:
        return "BAD_SHAPE"
    for layer, vec in base.items():
        if not isinstance(vec, list) or not vec or any(not _is_number(x) for x in vec):
            return "BAD_SHAPE"

    for m in models:
        params = m.get("params")
        if not isinstance(params, dict) or set(params) != set(base):
            return "BAD_SHAPE"
        for layer in base:
            vec = params[layer]
            if (not isinstance(vec, list) or len(vec) != len(base[layer])
                    or any(not _is_number(x) for x in vec)):
                return "BAD_SHAPE"
        if method in DARE_METHODS:
            u = m.get("u")
            if not isinstance(u, dict) or set(u) != set(base):
                return "BAD_SHAPE"
            for layer in base:
                uvec = u[layer]
                # u missing / ragged / non-numeric / out of [0, 1] (NaN too)
                if (not isinstance(uvec, list) or len(uvec) != len(base[layer])
                        or any(not _is_number(x) or not (0 <= x <= 1) for x in uvec)):
                    return "BAD_SHAPE"

    # structural checks (BAD_SHAPE) precede the finiteness sweep (NON_FINITE)
    for vec in base.values():
        if any(not math.isfinite(x) for x in vec):
            return "NON_FINITE"
    for m in models:
        for vec in m["params"].values():
            if any(not math.isfinite(x) for x in vec):
                return "NON_FINITE"

    lam = job.get("lambda", 1)
    if not _finite(lam):
        return "NON_FINITE"
    return None


def _trim(vec, density):
    """TIES trim: keep the k=ceil(density*n) largest |x| entries (stable ties)."""
    n = len(vec)
    with localcontext() as ctx:
        ctx.prec = 50
        product = (Decimal(str(density)) * Decimal(n)).to_integral_value(
            rounding="ROUND_CEILING")
        k = int(product)
    # rank by descending magnitude, ascending index; stable for equal |x|
    order = sorted(range(n), key=lambda i: (-abs(vec[i]), i))
    keep = set(order[:k])
    return [vec[i] if i in keep else 0.0 for i in range(n)]


def _elect_and_merge(vectors, weights):
    """TIES sign election (majority by accumulated magnitude) and weighted
    disjoint mean of the surviving components."""
    n = len(vectors[0])
    merged = [0.0] * n
    for i in range(n):
        pos = sum(v[i] for v in vectors if v[i] > 0)
        neg = sum(-v[i] for v in vectors if v[i] < 0)
        if pos == neg:
            sign = 0
        else:
            sign = 1 if pos > neg else -1
        num = 0.0
        den = 0.0
        for v, w in zip(vectors, weights):
            if sign and v[i] != 0 and (v[i] > 0) == (sign > 0):
                num += w * v[i]
                den += w
        merged[i] = num / den if den else 0.0
    return merged


def _layer_stats(vectors, dim):
    """kept: fraction of (model x coordinate) components still non-zero after
    the method-specific pruning; conflict: fraction of coordinates holding
    both positive and negative components after pruning."""
    kept = sum(1 for v in vectors for x in v if x != 0)
    conflict = sum(
        1 for i in range(dim)
        if any(v[i] > 0 for v in vectors) and any(v[i] < 0 for v in vectors))
    return (out(kept / (len(vectors) * dim)), out(conflict / dim))


def _contrib(models, weights, per_model_layers):
    """Absolute contribution share of each model to the merged increment.

    A model's contribution is the magnitude of what it actually puts into the
    merge: sum of |weight * surviving component| over every layer."""
    totals = [0.0] * len(models)
    for k, layers in enumerate(per_model_layers):
        totals[k] = sum(weights[k] * abs(x)
                        for vec in layers.values() for x in vec)
    total = sum(totals)
    return {m["name"]: (out(c / total) if total else 0.0)
            for m, c in zip(models, totals)}


def _slerp_layer(b, m, t):
    """Spherical interpolation b -> m at parameter t, per Shoemake (1985).

    Zero vectors or nearly parallel / anti-parallel ones fall back to linear
    interpolation (|dot| of unit vectors > 0.9995)."""
    nb = math.sqrt(sum(x * x for x in b))
    nm = math.sqrt(sum(x * x for x in m))
    if nb == 0.0 or nm == 0.0:
        return [(1 - t) * x + t * y for x, y in zip(b, m)]
    cos = sum(x * y for x, y in zip(b, m)) / (nb * nm)
    if abs(cos) > SLERP_PARALLEL_EPS:
        return [(1 - t) * x + t * y for x, y in zip(b, m)]
    cos = max(-1.0, min(1.0, cos))
    theta = math.acos(cos)
    sin_theta = math.sin(theta)
    c0 = math.sin((1 - t) * theta) / sin_theta
    c1 = math.sin(t * theta) / sin_theta
    return [c0 * x + c1 * y for x, y in zip(b, m)]


def run_job(job):
    method = job["method"]
    if method == "slerp":
        return _run_slerp(job)

    base, models = job["base"], job["models"]
    scale = job.get("lambda", 1)
    weights = [m["weight"] for m in models]
    params, stats = {}, {}
    # components actually contributed by each model after pruning / voting
    contrib_layers = [{} for _ in range(len(models))]

    for layer, b in base.items():
        deltas = [[x - y for x, y in zip(m["params"][layer], b)] for m in models]

        if method == "linear":
            pruned = deltas
            merged = [sum(w * v[i] for w, v in zip(weights, pruned))
                      for i in range(len(b))]
        elif method == "ties":
            pruned = [_trim(d, job["density"]) for d in deltas]
            merged = _elect_and_merge(pruned, weights)
        elif method == "dare_linear":
            drop_rate = job["drop_rate"]
            pruned = []
            for m, d in zip(models, deltas):
                kept = [x if u >= drop_rate else 0.0
                        for x, u in zip(d, m["u"][layer])]
                pruned.append([x / (1 - drop_rate) for x in kept])
            merged = [sum(w * v[i] for w, v in zip(weights, pruned))
                      for i in range(len(b))]
        else:  # dare_ties: DARE drop+rescale replaces the TIES trim step
            drop_rate = job["drop_rate"]
            pruned = []
            for m, d in zip(models, deltas):
                kept = [x if u >= drop_rate else 0.0
                        for x, u in zip(d, m["u"][layer])]
                pruned.append([x / (1 - drop_rate) for x in kept])
            merged = _elect_and_merge(pruned, weights)

        params[layer] = [out(y + scale * z) for y, z in zip(b, merged)]
        layer_kept, layer_conf = _layer_stats(pruned, len(b))
        stats[layer] = {"kept": layer_kept, "conflict": layer_conf}
        for k, v in enumerate(pruned):
            contrib_layers[k][layer] = v

    return {"params": params, "stats": stats,
            "contrib": _contrib(models, weights, contrib_layers)}


def _run_slerp(job):
    base, model = job["base"], job["models"][0]
    t = job["t"]
    params = {
        layer: [out(x) for x in _slerp_layer(b, model["params"][layer], t)]
        for layer, b in base.items()
    }
    return {"params": params, "stats": None, "contrib": None}


def evaluate(fixture):
    if not isinstance(fixture, dict) or not isinstance(fixture.get("jobs"), list):
        raise ValueError("fixture must be {jobs:[...]}")
    ids = set()
    for job in fixture["jobs"]:
        if not isinstance(job, dict):
            raise ValueError("every job must be an object")
        jid = job.get("id")
        if not isinstance(jid, str) or not jid or jid in ids:
            raise ValueError("job ids must be unique non-empty strings")
        ids.add(jid)
    rows = []
    for job in fixture["jobs"]:
        code = check(job)
        rows.append({"id": job["id"], "error": {"code": code}} if code
                    else {"id": job["id"], **run_job(job)})
    failed = sum("error" in r for r in rows)
    return {"jobs": rows, "ok": len(rows) - failed, "failed": failed}
