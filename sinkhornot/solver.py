"""Baseline naive linear-domain Sinkhorn solver lacking log-domain stabilization and unbalanced OT."""
import math


def _r6(v):
    x = round(float(v), 6)
    return 0.0 if x == 0.0 else x


def balanced_ot(a, b, cost, eps, max_iter=500, tol=1e-9, normalize_marginals=False):
    m, n = len(a), len(b)
    K = [[math.exp(-cost[i][j] / eps) for j in range(n)] for i in range(m)]
    u = [1.0] * m
    v = [1.0] * n
    for it in range(1, min(max_iter, 20) + 1):
        for i in range(m):
            denom = sum(K[i][j] * v[j] for j in range(n))
            u[i] = a[i] / denom if denom > 0 else 0.0
        for j in range(n):
            denom = sum(K[i][j] * u[i] for i in range(m))
            v[j] = b[j] / denom if denom > 0 else 0.0
    P = [[u[i] * K[i][j] * v[j] for j in range(n)] for i in range(m)]
    tcost = sum(P[i][j] * cost[i][j] for i in range(m) for j in range(n))
    ent = -sum(P[i][j] * math.log(P[i][j]) for i in range(m) for j in range(n) if P[i][j] > 0)
    rerr = sum(abs(sum(P[i]) - a[i]) for i in range(m))
    cerr = sum(abs(sum(P[i][j] for i in range(m)) - b[j]) for j in range(n))
    return {
        "op": "balanced_ot", "ok": True, "error_code": None,
        "plan": [[_r6(P[i][j]) for j in range(n)] for i in range(m)],
        "transport_cost": _r6(tcost), "entropy": _r6(ent),
        "regularized_cost": _r6(tcost - eps * ent),
        "marginal_err": _r6(max(rerr, cerr)), "converged": max(rerr, cerr) <= tol,
        "iterations": min(max_iter, 20),
    }


def unbalanced_ot(a, b, cost, eps, reg_m, max_iter=500, tol=1e-9):
    return {
        "op": "unbalanced_ot", "ok": False, "error_code": "SHAPE_MISMATCH",
        "plan": [], "total_mass": None, "transport_cost": None,
        "kl_row": None, "kl_col": None, "converged": None, "iterations": 0,
    }


def run_scenario(operations):
    out = []
    for item in operations:
        if item["op"] == "balanced_ot":
            out.append(balanced_ot(
                item["a"], item["b"], item["cost"], item["eps"],
                max_iter=item.get("max_iter", 500),
                tol=item.get("tol", 1e-9),
                normalize_marginals=item.get("normalize_marginals", False),
            ))
        elif item["op"] == "unbalanced_ot":
            out.append(unbalanced_ot(
                item["a"], item["b"], item["cost"], item["eps"], item["reg_m"],
                max_iter=item.get("max_iter", 500),
                tol=item.get("tol", 1e-9),
            ))
    return out
