"""Exact Shapley / Shapley interaction / constrained KernelSHAP attribution engine.

Implements:
  * Shapley (1953) exact values over a complete coalition value function.
  * Grabisch & Roubens (1999) second-order Shapley interaction index.
  * Dummy / Symmetry axiom detection.
  * Lundberg & Lee (2017, Section 4) KernelSHAP: Shapley kernel weights,
    removal of the all-zero / all-one masks and a constrained weighted
    least-squares solve that satisfies the efficiency axiom exactly.
"""
import math
from fractions import Fraction
from itertools import combinations


def _frac(value):
    """Exact rational representation of a numeric value."""
    return Fraction(value)


def _r6(value):
    """Round to 6 decimals, normalising negative zero."""
    x = round(float(value), 6)
    return 0.0 if x == 0.0 else x


# ---------------------------------------------------------------------------
# Coalition value function
# ---------------------------------------------------------------------------

def _parse_coalitions(features, coalitions):
    """Return a dict mapping frozenset(subset) -> Fraction, or None if invalid.

    A valid value function must cover every one of the ``2**M`` subsets, may
    not reference unknown features and may not contain two different values for
    the same subset written with a different order.
    """
    n = len(features)
    feature_set = set(features)
    values = {}
    for key, raw in coalitions.items():
        if not isinstance(key, str):
            return None
        if key == "":
            subset = frozenset()
        else:
            parts = key.split(",")
            # Empty tokens, unknown features and repeated features are invalid.
            if any(p == "" for p in parts):
                return None
            if any(p not in feature_set for p in parts):
                return None
            if len(set(parts)) != len(parts):
                return None
            subset = frozenset(parts)
        val = _frac(raw)
        if subset in values:
            if values[subset] != val:
                return None
            continue
        values[subset] = val

    for mask in range(1 << n):
        subset = frozenset(features[i] for i in range(n) if (mask >> i) & 1)
        if subset not in values:
            return None
    return values


def _exact_error(code):
    return {
        "op": "exact_shapley", "ok": False, "error_code": code,
        "base_value": None, "full_value": None,
        "shapley_values": {}, "efficiency_residual": None,
        "dummy_features": [], "symmetric_pairs": [], "interactions": [],
    }


def _shapley_values(features, values):
    n = len(features)
    out = {}
    for f in features:
        others = [g for g in features if g != f]
        total = Fraction(0)
        for k in range(len(others) + 1):
            weight = Fraction(math.factorial(k) * math.factorial(n - k - 1),
                              math.factorial(n))
            for subset in combinations(others, k):
                key = frozenset(subset)
                marginal = values[key | {f}] - values[key]
                total += weight * marginal
        out[f] = total
    return out


def _interactions(features, values):
    """Grabisch & Roubens (1999) second-order Shapley interaction index."""
    n = len(features)
    interactions = []
    for i in range(n):
        for j in range(i + 1, n):
            fi, fj = features[i], features[j]
            rest = [features[k] for k in range(n) if k not in (i, j)]
            total = Fraction(0)
            for k in range(len(rest) + 1):
                # (n - k - 2)! k! / (n - 1)! for the pair {i, j}
                weight = Fraction(math.factorial(n - k - 2) * math.factorial(k),
                                  math.factorial(n - 1))
                for subset in combinations(rest, k):
                    key = frozenset(subset)
                    delta = (values[key | {fi, fj}]
                             - values[key | {fi}]
                             - values[key | {fj}]
                             + values[key])
                    total += weight * delta
            interactions.append({"pair": [fi, fj], "value": _r6(total)})
    return interactions


def _dummy_features(features, values):
    """Features satisfying the Dummy axiom (null players).

    A feature is a dummy when adding it never changes a coalition's value,
    i.e. ``v(S union {i}) == v(S)`` for every ``S`` not containing ``i``.
    Such a feature must receive a Shapley value of exactly 0.
    """
    dummies = []
    for f in features:
        others = [g for g in features if g != f]
        is_dummy = True
        for k in range(len(others) + 1):
            for subset in combinations(others, k):
                key = frozenset(subset)
                if values[key | {f}] != values[key]:
                    is_dummy = False
                    break
            if not is_dummy:
                break
        if is_dummy:
            dummies.append(f)
    return dummies


def _symmetric_pairs(features, values):
    n = len(features)
    pairs = []
    for i in range(n):
        for j in range(i + 1, n):
            fi, fj = features[i], features[j]
            rest = [features[k] for k in range(n) if k not in (i, j)]
            symmetric = True
            for k in range(len(rest) + 1):
                for subset in combinations(rest, k):
                    key = frozenset(subset)
                    if values[key | {fi}] != values[key | {fj}]:
                        symmetric = False
                        break
                if not symmetric:
                    break
            if symmetric:
                pairs.append([fi, fj])
    return pairs


def exact_shapley(features, coalitions):
    """Exact Shapley values, second-order interactions and axiom diagnostics."""
    values = _parse_coalitions(features, coalitions)
    if values is None:
        return _exact_error("INCOMPLETE_COALITIONS")

    base = values[frozenset()]
    full = values[frozenset(features)]
    shaps = _shapley_values(features, values)
    residual = abs(sum(shaps.values()) - (full - base))

    return {
        "op": "exact_shapley", "ok": True, "error_code": None,
        "base_value": _r6(base), "full_value": _r6(full),
        "shapley_values": {f: _r6(v) for f, v in shaps.items()},
        "efficiency_residual": _r6(residual),
        "dummy_features": _dummy_features(features, values),
        "symmetric_pairs": _symmetric_pairs(features, values),
        "interactions": _interactions(features, values),
    }


# ---------------------------------------------------------------------------
# KernelSHAP (Lundberg & Lee 2017, Section 4)
# ---------------------------------------------------------------------------

def _kernel_error(code, used=0):
    return {
        "op": "kernel_shap", "ok": False, "error_code": code,
        "shapley_values": {}, "efficiency_residual": None,
        "used_samples": used,
    }


def _matrix_rank(rows, ncols):
    """Exact rank of an integer/rational matrix (fraction arithmetic)."""
    mat = [[Fraction(x) for x in row] for row in rows]
    nrows = len(mat)
    rank = 0
    for col in range(ncols):
        pivot = None
        for r in range(rank, nrows):
            if mat[r][col] != 0:
                pivot = r
                break
        if pivot is None:
            continue
        mat[rank], mat[pivot] = mat[pivot], mat[rank]
        pv = mat[rank][col]
        mat[rank] = [x / pv for x in mat[rank]]
        for r in range(nrows):
            if r != rank and mat[r][col] != 0:
                factor = mat[r][col]
                mat[r] = [a - factor * b for a, b in zip(mat[r], mat[rank])]
        rank += 1
        if rank == nrows:
            break
    return rank


def _solve_linear(matrix, rhs, tol=1e-12):
    """Solve a dense linear system with partial pivoting; None if singular."""
    n = len(matrix)
    aug = [list(matrix[i]) + [float(rhs[i])] for i in range(n)]
    scale = max((abs(x) for row in aug for x in row[:n]), default=0.0)
    threshold = tol * max(1.0, scale)
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[pivot][col]) <= threshold:
            return None
        aug[col], aug[pivot] = aug[pivot], aug[col]
        pv = aug[col][col]
        for r in range(col + 1, n):
            factor = aug[r][col] / pv
            if factor == 0.0:
                continue
            for c in range(col, n + 1):
                aug[r][c] -= factor * aug[col][c]
    sol = [0.0] * n
    for r in range(n - 1, -1, -1):
        acc = aug[r][n] - sum(aug[r][c] * sol[c] for c in range(r + 1, n))
        sol[r] = acc / aug[r][r]
    return sol


def _validate_mask(mask, m):
    """Return the integer mask as a list of 0/1 ints, or None if invalid."""
    if not isinstance(mask, list) or len(mask) != m:
        return None
    out = []
    for bit in mask:
        if isinstance(bit, bool) or not isinstance(bit, (int, float)):
            return None
        if bit not in (0, 1):
            return None
        out.append(int(bit))
    return out


def kernel_shap(features, base_value, full_value, samples):
    """Constrained weighted least-squares KernelSHAP solution."""
    m = len(features)

    rows = []
    for sample in samples:
        if not isinstance(sample, dict):
            return _kernel_error("INVALID_MASK")
        mask = _validate_mask(sample.get("mask"), m)
        if mask is None:
            return _kernel_error("INVALID_MASK")
        value = sample.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return _kernel_error("INVALID_MASK")
        rows.append((mask, float(value)))

    # Drop the all-zero and all-one masks: their Shapley kernel weight is
    # infinite, so they are replaced by the exact efficiency constraint.
    kept = [row for row in rows if 0 < sum(row[0]) < m]
    used = len(kept)
    if used == 0 and m > 1:
        return _kernel_error("RANK_DEFICIENT", used)

    # Identifiability: the weighted design plus the sum-to-one constraint must
    # span R^M.  Otherwise a non-trivial direction satisfies both Xv = 0 and
    # sum(v) = 0, leaving the solution non-unique.
    rank_rows = [row[0] for row in kept] + [[1] * m]
    if _matrix_rank(rank_rows, m) < m:
        return _kernel_error("RANK_DEFICIENT", used)

    base = float(base_value)
    delta = float(full_value) - base

    # Normal equations of the weighted least squares problem
    #   min sum_z w(z) * (value(z) - base - sum_i phi_i z_i)^2
    norm = [[0.0] * m for _ in range(m)]
    rhs = [0.0] * m
    for mask, value in kept:
        k = sum(mask)
        weight = (m - 1) / (math.comb(m, k) * k * (m - k))
        target = value - base
        for i in range(m):
            if mask[i]:
                rhs[i] += weight * target
                for j in range(m):
                    if mask[j]:
                        norm[i][j] += weight

    # KKT system enforcing sum(phi) = delta exactly.
    size = m + 1
    kkt = [[0.0] * size for _ in range(size)]
    krhs = [0.0] * size
    for i in range(m):
        for j in range(m):
            kkt[i][j] = norm[i][j]
        kkt[i][m] = 1.0
        kkt[m][i] = 1.0
        krhs[i] = rhs[i]
    krhs[m] = delta

    sol = _solve_linear(kkt, krhs)
    if sol is None:
        return _kernel_error("RANK_DEFICIENT", used)

    phi = sol[:m]
    residual = abs(sum(phi) - delta)
    return {
        "op": "kernel_shap", "ok": True, "error_code": None,
        "shapley_values": {f: _r6(phi[i]) for i, f in enumerate(features)},
        "efficiency_residual": _r6(residual),
        "used_samples": used,
    }


def run_scenario(operations):
    out = []
    for item in operations:
        op = item.get("op")
        if op == "exact_shapley":
            out.append(exact_shapley(item["features"], item["coalitions"]))
        elif op == "kernel_shap":
            out.append(kernel_shap(item["features"], item["base_value"],
                                   item["full_value"], item["samples"]))
    return out
