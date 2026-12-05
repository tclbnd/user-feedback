"""Log-domain stabilized entropic optimal transport solvers.

Implements:
  * balanced entropic OT with log-domain Sinkhorn iterations
    (Cuturi 2013; Peyré & Cuturi 2019, computational foundations, ch. 4),
  * unbalanced KL-penalized OT with log-domain scaling iterations
    (Chizat, Peyré, Schmitzer, Vialard 2018, scaling factor tau).

Pure Python 3.9 standard library only.  All math lives in the log domain,
so kernels such as exp(-C / eps) never underflow even for very small
regularization, and zero-mass support rows/columns are isolated instead of
feeding log(0) into the iterations.
"""
import math

NEG_INF = float("-inf")


def _r6(v):
    """Round to 6 decimals, normalize signed zero and pass through None."""
    if v is None:
        return None
    x = round(float(v), 6)
    return 0.0 if x == 0.0 else x


def _logsum_exp(values):
    """Numerically stable log(sum(exp(x))); supports -inf entries."""
    m = NEG_INF
    finite = []
    for x in values:
        if x != NEG_INF:
            finite.append(x)
            if x > m:
                m = x
    if m == NEG_INF:  # all -inf / empty
        return NEG_INF
    s = 0.0
    for x in finite:
        s += math.exp(x - m)
    if s <= 0.0:
        # Every term underflowed even after centering (extreme C / eps):
        # fall back to exact sequential log-add-exp, which never underflows.
        acc = finite[0]
        for x in finite[1:]:
            if x > acc:
                acc, x = x, acc
            acc = acc + math.log1p(math.exp(x - acc))
        return acc
    return m + math.log(s)


def generalized_kl(p, q):
    r"""Generalized Kullback-Leibler divergence KL(p | q).

    KL(p|q) = sum_i p_i log(p_i / q_i) - p_i + q_i with the conventions
    0 log 0 = 0 and p log 0 = +inf for p > 0 (Chizat et al. 2018).
    """
    total = 0.0
    for pi, qi in zip(p, q):
        if pi > 0.0:
            if qi <= 0.0:
                return float("inf")
            total += pi * math.log(pi / qi) - pi + qi
        else:
            total += qi
    return total


def _validate_inputs(a, b, cost, require_unit_mass, normalize_marginals):
    """Shared shape / marginal validation. Returns an error code or None."""
    m, n = len(a), len(b)
    if m == 0 or n == 0 or len(cost) != m or any(len(row) != n for row in cost):
        return "SHAPE_MISMATCH"

    def _bad_mass(x):
        return (isinstance(x, bool) or not isinstance(x, (int, float))
                or x < 0.0 or not math.isfinite(x))

    if any(_bad_mass(x) for x in a) or any(_bad_mass(y) for y in b):
        return "INVALID_MARGINAL"
    if any(any(not math.isfinite(z) or isinstance(z, bool)
               or not isinstance(z, (int, float)) for z in row) for row in cost):
        return "INVALID_MARGINAL"
    if sum(a) <= 0.0 or sum(b) <= 0.0:
        return "INVALID_MARGINAL"
    if require_unit_mass and not normalize_marginals:
        if abs(sum(a) - 1.0) > 1e-8 or abs(sum(b) - 1.0) > 1e-8:
            return "UNNORMALIZED_MARGINAL"
    return None


def _balanced_error(code):
    return {
        "op": "balanced_ot", "ok": False, "error_code": code,
        "plan": [], "transport_cost": None, "entropy": None,
        "regularized_cost": None, "marginal_err": None,
        "converged": None, "iterations": 0,
    }


def _unbalanced_error(code):
    return {
        "op": "unbalanced_ot", "ok": False, "error_code": code,
        "plan": [], "total_mass": None, "transport_cost": None,
        "kl_row": None, "kl_col": None, "converged": None, "iterations": 0,
    }


def balanced_ot(a, b, cost, eps, max_iter=500, tol=1e-9, normalize_marginals=False):
    """Balanced entropic OT via log-domain Sinkhorn (Cuturi 2013 / PC2019).

    The plan is parameterized as P = exp(f + g - C / eps); dual potentials
    are updated with log-sum-exp reductions so no exponential is ever
    evaluated on the raw (underflow-prone) kernel.  Zero-mass rows/columns
    are isolated on positive support sets and simply carry zero plan mass.
    """
    err = _validate_inputs(a, b, cost, True, normalize_marginals)
    if err is not None:
        return _balanced_error(err)

    a = [float(x) for x in a]
    b = [float(y) for y in b]
    if normalize_marginals:
        sa, sb = sum(a), sum(b)
        a = [x / sa for x in a]
        b = [y / sb for y in b]

    m, n = len(a), len(b)
    # Isolate zero-mass support: iterations only touch positive rows/cols.
    rows = [i for i in range(m) if a[i] > 0.0]
    cols = [j for j in range(n) if b[j] > 0.0]
    log_a = [math.log(a[i]) for i in rows]
    log_b = [math.log(b[j]) for j in cols]
    log_m = [[-cost[i][j] / eps for j in cols] for i in rows]
    ma, na = len(rows), len(cols)

    f = [0.0] * ma
    g = [0.0] * na
    iterations = 0
    marginal_err = float("inf")
    converged = False

    for iterations in range(1, max_iter + 1):
        # Row scaling: f_i = log a_i - logsumexp_j(logM_ij + g_j)
        for i in range(ma):
            lse = _logsum_exp(log_m[i][j] + g[j] for j in range(na))
            f[i] = NEG_INF if lse == NEG_INF else log_a[i] - lse
        # Column scaling: g_j = log b_j - logsumexp_i(logM_ij + f_i)
        for j in range(na):
            lse = _logsum_exp(log_m[i][j] + f[i] for i in range(ma))
            g[j] = NEG_INF if lse == NEG_INF else log_b[j] - lse

        # Marginals reconstructed in the log domain, then exponentiated only
        # into well-scaled mass values (no raw kernel underflow possible).
        row_mass = [0.0] * m
        col_mass = [0.0] * n
        for ui, i in enumerate(rows):
            row_mass[i] = math.exp(
                _logsum_exp(log_m[ui][j] + f[ui] + g[j] for j in range(na)))
        for uj, j in enumerate(cols):
            col_mass[j] = math.exp(
                _logsum_exp(log_m[i][uj] + f[i] + g[uj] for i in range(ma)))

        row_err = sum(abs(row_mass[i] - a[i]) for i in range(m))
        col_err = sum(abs(col_mass[j] - b[j]) for j in range(n))
        marginal_err = max(row_err, col_err)
        if marginal_err <= tol:
            converged = True
            break

    # Materialize the plan in the log domain; inactive support stays at 0.
    log_plan = [[NEG_INF] * n for _ in range(m)]
    for ui, i in enumerate(rows):
        for uj, j in enumerate(cols):
            log_plan[i][j] = log_m[ui][uj] + f[ui] + g[uj]
    plan = [[0.0 if lp == NEG_INF else math.exp(lp) for lp in row]
            for row in log_plan]

    transport_cost = 0.0
    entropy = 0.0
    for i in range(m):
        for j in range(n):
            lp = log_plan[i][j]
            if lp == NEG_INF:
                continue
            p_ij = math.exp(lp)
            transport_cost += p_ij * cost[i][j]
            entropy -= p_ij * lp  # H(P) = -sum P log P, natural logarithm
    regularized_cost = transport_cost - eps * entropy

    return {
        "op": "balanced_ot", "ok": True, "error_code": None,
        "plan": [[_r6(plan[i][j]) for j in range(n)] for i in range(m)],
        "transport_cost": _r6(transport_cost),
        "entropy": _r6(entropy),
        "regularized_cost": _r6(regularized_cost),
        "marginal_err": _r6(marginal_err),
        "converged": converged,
        "iterations": iterations,
    }


def unbalanced_ot(a, b, cost, eps, reg_m, max_iter=500, tol=1e-9):
    """Unbalanced KL-penalized entropic OT (Chizat et al. 2018).

    Solves min_P <P, C> + eps KL(P | a b^T) + reg_m KL(P1 | a)
    + reg_m KL(P^T 1 | b) with log-domain Sinkhorn-like scaling updates
    using tau = reg_m / (reg_m + eps).  Marginals need not share mass.
    """
    err = _validate_inputs(a, b, cost, False, False)
    if err is not None:
        return _unbalanced_error(err)

    a = [float(x) for x in a]
    b = [float(y) for y in b]
    m, n = len(a), len(b)
    rows = [i for i in range(m) if a[i] > 0.0]
    cols = [j for j in range(n) if b[j] > 0.0]
    log_a = [math.log(a[i]) for i in rows]
    log_b = [math.log(b[j]) for j in cols]
    log_m = [[-cost[i][j] / eps for j in cols] for i in rows]
    ma, na = len(rows), len(cols)

    tau = reg_m / (reg_m + eps)
    f = [0.0] * ma
    g = [0.0] * na
    iterations = 0
    converged = False

    for iterations in range(1, max_iter + 1):
        f_prev = f[:]
        g_prev = g[:]
        # Chizat et al. 2018, eq. (3.4): damped log-domain scaling.
        for i in range(ma):
            lse = _logsum_exp(log_m[i][j] + g[j] for j in range(na))
            f[i] = NEG_INF if lse == NEG_INF else tau * (log_a[i] - lse)
        for j in range(na):
            lse = _logsum_exp(log_m[i][j] + f[i] for i in range(ma))
            g[j] = NEG_INF if lse == NEG_INF else tau * (log_b[j] - lse)

        step = max(
            max((abs(f[i] - f_prev[i]) for i in range(ma)), default=0.0),
            max((abs(g[j] - g_prev[j]) for j in range(na)), default=0.0),
        )
        if step <= tol:
            converged = True
            break

    log_plan = [[NEG_INF] * n for _ in range(m)]
    for ui, i in enumerate(rows):
        for uj, j in enumerate(cols):
            log_plan[i][j] = log_m[ui][uj] + f[ui] + g[uj]
    plan = [[0.0 if lp == NEG_INF else math.exp(lp) for lp in row]
            for row in log_plan]

    row_mass = [sum(row) for row in plan]
    col_mass = [sum(plan[i][j] for i in range(m)) for j in range(n)]
    total_mass = sum(row_mass)
    transport_cost = sum(plan[i][j] * cost[i][j]
                         for i in range(m) for j in range(n))
    kl_row = generalized_kl(a, row_mass)
    kl_col = generalized_kl(b, col_mass)

    return {
        "op": "unbalanced_ot", "ok": True, "error_code": None,
        "plan": [[_r6(plan[i][j]) for j in range(n)] for i in range(m)],
        "total_mass": _r6(total_mass),
        "transport_cost": _r6(transport_cost),
        "kl_row": _r6(kl_row),
        "kl_col": _r6(kl_col),
        "converged": converged,
        "iterations": iterations,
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
