"""隐式反馈矩阵分解审计：交替最小二乘训练、目标函数、推荐与新用户折叠。"""

import math


class ALSError(ValueError):
    """携带错误码的输入错误。"""


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _int(value, low, high=None):
    return type(value) is int and value >= low and (high is None or value <= high)


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _matrix(raw, rows, cols):
    if not isinstance(raw, list) or len(raw) != rows:
        raise ALSError("BAD_INIT")
    out = []
    for row in raw:
        if not isinstance(row, list) or len(row) != cols or not all(_finite(v) for v in row):
            raise ALSError("BAD_INIT")
        out.append([float(v) for v in row])
    return out


def _aggregate(raw, ranges, code):
    if not isinstance(raw, list):
        raise ALSError(code)
    out = {}
    for entry in raw:
        if not isinstance(entry, list) or len(entry) != len(ranges) + 1:
            raise ALSError(code)
        *key, r = entry
        if not all(_int(k, 0, n - 1) for k, n in zip(key, ranges)) or not _finite(r):
            raise ALSError(code)
        out[tuple(key)] = float(r)
    return out


def _model(raw):
    if not isinstance(raw, dict):
        raise ALSError("BAD_MODEL")
    k, alpha, reg, iters = raw.get("factors"), raw.get("alpha"), raw.get("reg"), raw.get("iters")
    if not _int(k, 1) or not _finite(alpha) or alpha < 0 or not _finite(reg) or reg <= 0 or not _int(iters, 0):
        raise ALSError("BAD_MODEL")
    return {"factors": k, "alpha": float(alpha), "reg": float(reg), "iters": iters}


def confidence(r, model):
    return model["alpha"] * r


def solve(a, b):
    n = len(b)
    m = [list(row) + [v] for row, v in zip(a, b)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        m[col], m[piv] = m[piv], m[col]
        for r in range(col + 1, n):
            f = m[r][col] / m[col][col]
            for c in range(col, n + 1):
                m[r][c] -= f * m[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (m[r][n] - sum(m[r][c] * x[c] for c in range(r + 1, n))) / m[r][r]
    return x


def solve_rows(fixed, observed, n_rows, model):
    k = model["factors"]
    out = []
    for row in range(n_rows):
        obs = [(fixed[j], confidence(r, model)) for j, r in observed.get(row, {}).items()]
        lam = model["reg"] * len(obs)
        a = [[sum(c * y[p] * y[q] for y, c in obs) + (lam if p == q else 0.0) for q in range(k)] for p in range(k)]
        b = [sum(c * y[p] for y, c in obs) for p in range(k)]
        out.append(solve(a, b))
    return out


def objective(users, items, obs, model):
    return sum(confidence(r, model) * (1.0 - _dot(users[u], items[i])) ** 2 for (u, i), r in obs.items())


def _top(x, items, topk):
    scores = {i: _dot(x, y) for i, y in enumerate(items)}
    order = sorted(scores, key=lambda i: (scores[i], i), reverse=True)[:topk]
    return {"items": order, "scores": [scores[i] for i in order]}


def _query(raw, n_users, n_items):
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ALSError("BAD_QUERY")
    topk, users, fold = raw.get("topk"), raw.get("users", []), raw.get("fold_in", [])
    if not _int(topk, 1, n_items) or not isinstance(users, list) or not isinstance(fold, list):
        raise ALSError("BAD_QUERY")
    folded = [{i: r for (i,), r in _aggregate(f, (n_items,), "BAD_QUERY").items()} for f in fold]
    return {"topk": topk, "users": users, "fold_in": folded}


def evaluate(doc):
    if not isinstance(doc, dict):
        raise ALSError("BAD_FIXTURE")
    n_users, n_items = doc.get("n_users"), doc.get("n_items")
    if not _int(n_users, 1) or not _int(n_items, 1):
        raise ALSError("BAD_INTERACTIONS")
    obs = _aggregate(doc.get("interactions"), (n_users, n_items), "BAD_INTERACTIONS")
    model = _model(doc.get("model"))
    init = doc.get("init")
    if not isinstance(init, dict):
        raise ALSError("BAD_INIT")
    users = _matrix(init.get("users"), n_users, model["factors"])
    items = _matrix(init.get("items"), n_items, model["factors"])
    query = _query(doc.get("query"), n_users, n_items)

    by_user, by_item = {}, {}
    for (u, i), r in obs.items():
        by_user.setdefault(u, {})[i] = r
        by_item.setdefault(i, {})[u] = r
    loss = [objective(users, items, obs, model)]
    for _ in range(model["iters"]):
        users, items = solve_rows(items, by_user, n_users, model), solve_rows(users, by_item, n_items, model)
        loss.append(objective(users, items, obs, model))

    recs, folded = [], []
    if query:
        for u in query["users"]:
            recs.append({"user": u, **_top(users[u], items, query["topk"])})
        for seen in query["fold_in"]:
            x = solve_rows(items, {0: seen}, 1, model)[0]
            folded.append({"factor": x, **_top(x, items, query["topk"])})
    return {
        "n_users": n_users, "n_items": n_items, "factors": model["factors"],
        "loss": loss, "users": users, "items": items,
        "recommendations": recs, "fold_in": folded,
    }
