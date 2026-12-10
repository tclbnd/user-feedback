#include "driftcore.h"

#include <math.h>
#include <stdlib.h>

#define DC_MAX_BINS 256
#define DC_EPS 1e-6

/*
 * All hot paths operate on interleaved (weight, value) double pairs:
 *   recs[2*i] = weight_i, recs[2*i+1] = value_i
 * The pair layout is exactly the DFSM0001 on-disk record layout in native
 * (little-endian) double order, so the Python loader can hand the file
 * buffer straight here.  Sorting orders whole 16-byte pairs by value.
 */

static int dc_pair_cmp(const void *a, const void *b) {
    const double xa = ((const double *)a)[1];
    const double xb = ((const double *)b)[1];
    if (xa < xb) return -1;
    if (xa > xb) return 1;
    return 0;
}

static int dc_pairs_sorted(const double *r, int64_t n) {
    for (int64_t i = 1; i < n; ++i) {
        if (r[2 * (i - 1) + 1] > r[2 * i + 1]) return 0;
    }
    return 1;
}

/* Weights must be finite and strictly positive; values must be finite. */
static int dc_validate_pairs(const double *r, int64_t n) {
    for (int64_t i = 0; i < n; ++i) {
        double w = r[2 * i];
        double x = r[2 * i + 1];
        if (!isfinite(w) || !(w > 0.0) || !isfinite(x)) return -2;
    }
    return 0;
}

/*
 * Weighted quantile per the README definition: sorted values with normalized
 * positive weights and midpoint cumulative positions
 *     c_i = (sum_{k<i} w_k + 0.5*w_i) / W
 * with piecewise-linear interpolation between (c_i, x_i), clamped to
 * x_0 / x_{n-1} outside the endpoint midpoints.
 *
 * Interpolation is evaluated in coordinates shifted by the minimum value so
 * that streams translated to ~1e9 (or generated at tiny scale with offset)
 * do not suffer cancellation in the span; the result is shifted back.  On this
 * ABI long double equals double, so the shifted-coordinate exact-difference
 * property (Sterbenz) is what keeps interval/span precision.
 */
static double dc_weighted_quantile(const double *r, int64_t n, double W,
                                   double prob) {
    const double x0 = r[1];
    double prefix = 0.0;
    double c_prev = 0.0;
    double y_prev = 0.0;
    for (int64_t i = 0; i < n; ++i) {
        const double w = r[2 * i];
        const double x = r[2 * i + 1];
        const double c = (prefix + 0.5 * w) / W;
        const double y = x - x0;
        if (i == 0) {
            if (prob <= c) return x;
        } else if (prob <= c) {
            const double denom = c - c_prev;
            double t = denom > 0.0 ? (prob - c_prev) / denom : 0.0;
            if (t < 0.0) t = 0.0;
            if (t > 1.0) t = 1.0;
            const double yq = y_prev + t * (y - y_prev);
            return x0 + yq;
        }
        c_prev = c;
        y_prev = y;
        prefix += w;
    }
    return r[2 * (n - 1) + 1];
}

/* Core computation.  Both pair arrays must be sorted ascending by value and
 * validated; their buffers may be the caller's writable sorted records. */
static int dc_compute_pairs(double *p, int64_t np, double *q, int64_t nq,
                            int bins, DriftMetrics *out) {
    double Wp = 0.0, Wq = 0.0;
    for (int64_t i = 0; i < np; ++i) Wp += p[2 * i];
    for (int64_t i = 0; i < nq; ++i) Wq += q[2 * i];
    if (!(Wp > 0.0) || !(Wq > 0.0) || !isfinite(Wp) || !isfinite(Wq)) return -2;

    /* ---- weighted quantiles / spans ---- */
    const double ref_q25 = dc_weighted_quantile(p, np, Wp, 0.25);
    const double ref_q50 = dc_weighted_quantile(p, np, Wp, 0.50);
    const double ref_q75 = dc_weighted_quantile(p, np, Wp, 0.75);
    const double cur_q50 = dc_weighted_quantile(q, nq, Wq, 0.50);
    const double cur_q25 = dc_weighted_quantile(q, nq, Wq, 0.25);
    const double cur_q75 = dc_weighted_quantile(q, nq, Wq, 0.75);

    /* ---- weighted equal-frequency (quantile) PSI bins from reference P ----
     * Internal lower boundaries e_k = inf{x : F_P(x) >= k/B}, k=1..B-1,
     * using the right-continuous weighted empirical CDF with all records at
     * an equal value coalesced by the crossing scan.  Coincident boundaries
     * are stored as equal values and naturally produce empty intervals. */
    double *edge = (double *)calloc((size_t)(bins - 1), sizeof(double));
    double *hp = (double *)calloc((size_t)bins, sizeof(double));
    double *hq = (double *)calloc((size_t)bins, sizeof(double));
    if (!edge || !hp || !hq) {
        free(edge);
        free(hp);
        free(hq);
        return -4;
    }

    int bk = 1;
    double cum = 0.0;
    int64_t i = 0;
    while (i < np && bk < bins) {
        const double v = p[2 * i + 1];
        while (i < np && p[2 * i + 1] == v) {
            cum += p[2 * i];
            ++i;
        }
        while (bk < bins &&
               cum * (double)bins >= (double)bk * Wp) {
            edge[bk - 1] = v;
            ++bk;
        }
    }
    /* F_P(max) = 1, so every level k/B with k < B is reached by the end. */

    /* Bin index equals the number of internal boundaries <= x:
     *   0           : x < e_1
     *   k (1..B-2)  : e_k <= x < e_{k+1}
     *   B-1         : x >= e_{B-1}
     * Because x and edge[] are both nondecreasing this is one linear sweep. */
    int b = 0;
    for (int64_t k = 0; k < np; ++k) {
        const double x = p[2 * k + 1];
        while (b < bins - 1 && edge[b] <= x) ++b;
        hp[b] += p[2 * k];
    }
    b = 0;
    for (int64_t k = 0; k < nq; ++k) {
        const double x = q[2 * k + 1];
        while (b < bins - 1 && edge[b] <= x) ++b;
        hq[b] += q[2 * k];
    }

    /* Normalize in probability space BEFORE smoothing; the 1e-6 floor is
     * therefore invariant to a global rescaling of all raw weights. */
    const double eps = DC_EPS;
    const double smooth_den = 1.0 + (double)bins * eps;
    double psi = 0.0;
    for (int k = 0; k < bins; ++k) {
        const double pp = (hp[k] / Wp + eps) / smooth_den;
        const double qq = (hq[k] / Wq + eps) / smooth_den;
        psi += (pp - qq) * log(pp / qq);
    }
    if (psi < 0.0) psi = 0.0;  /* termwise non-negative; only roundoff can be negative */

    /* ---- joint sweep with tie coalescing: weighted KS and exact W1 ----
     * At each distinct union value all equal-valued records of BOTH streams
     * are added before taking |F_P - F_Q|, so ties never create phantom
     * intermediate CDF steps and the result is exactly symmetric under
     * swapping the streams.  W1 = sum over inter-event intervals of
     * |D_after_prev_event| * width; widths use the shifted coordinate to keep
     * large-offset / tiny-scale spans accurate. */
    const double origin = p[1] < q[1] ? p[1] : q[1];
    int64_t ip = 0, jq = 0;
    double cp = 0.0, cq = 0.0;
    double ks = 0.0, w1 = 0.0;
    double prev_y = 0.0, prev_D = 0.0;
    int have_prev = 0;

    while (ip < np || jq < nq) {
        double v;
        if (jq >= nq || (ip < np && p[2 * ip + 1] <= q[2 * jq + 1])) {
            v = p[2 * ip + 1];
        } else {
            v = q[2 * jq + 1];
        }
        while (ip < np && p[2 * ip + 1] == v) {
            cp += p[2 * ip];
            ++ip;
        }
        while (jq < nq && q[2 * jq + 1] == v) {
            cq += q[2 * jq];
            ++jq;
        }

        const double D = cp / Wp - cq / Wq;
        const double d = fabs(D);
        if (d > ks) ks = d;

        const double y = v - origin;
        if (have_prev) {
            double width = y - prev_y;
            if (width < 0.0) width = 0.0;
            w1 += fabs(prev_D) * width;
        }
        prev_y = y;
        prev_D = D;
        have_prev = 1;
    }

    free(edge);
    free(hp);
    free(hq);

    out->ks = ks;
    out->w1 = w1;
    out->psi = psi;
    out->ref_q25 = ref_q25;
    out->ref_q50 = ref_q50;
    out->ref_q75 = ref_q75;
    out->ref_iqr = ref_q75 - ref_q25;
    out->cur_q50 = cur_q50;
    out->cur_iqr = cur_q75 - cur_q25;
    return 0;
}

int dc_compare_records(int64_t np, double *precs,
                       int64_t nq, double *qrecs,
                       int bins, DriftMetrics *out) {
    if (np <= 0 || nq <= 0 || !precs || !qrecs || !out ||
        bins < 2 || bins > DC_MAX_BINS) {
        return -1;
    }
    if (dc_validate_pairs(precs, np) != 0 || dc_validate_pairs(qrecs, nq) != 0) {
        return -2;
    }
    if (!dc_pairs_sorted(precs, np)) {
        qsort(precs, (size_t)np, 2 * sizeof(double), dc_pair_cmp);
    }
    if (!dc_pairs_sorted(qrecs, nq)) {
        qsort(qrecs, (size_t)nq, 2 * sizeof(double), dc_pair_cmp);
    }
    return dc_compute_pairs(precs, np, qrecs, nq, bins, out);
}

int dc_compare_arrays(int64_t np, const double *pw, const double *px,
                      int64_t nq, const double *qw, const double *qx,
                      int bins, DriftMetrics *out) {
    if (np <= 0 || nq <= 0 || !pw || !px || !qw || !qx || !out ||
        bins < 2 || bins > DC_MAX_BINS) {
        return -1;
    }

    double *pairs_p = (double *)malloc((size_t)np * 2 * sizeof(double));
    double *pairs_q = (double *)malloc((size_t)nq * 2 * sizeof(double));
    if (!pairs_p || !pairs_q) {
        free(pairs_p);
        free(pairs_q);
        return -4;
    }
    for (int64_t i = 0; i < np; ++i) {
        pairs_p[2 * i] = pw[i];
        pairs_p[2 * i + 1] = px[i];
    }
    for (int64_t i = 0; i < nq; ++i) {
        pairs_q[2 * i] = qw[i];
        pairs_q[2 * i + 1] = qx[i];
    }

    int rc = dc_compare_records(np, pairs_p, nq, pairs_q, bins, out);
    free(pairs_p);
    free(pairs_q);
    return rc;
}
