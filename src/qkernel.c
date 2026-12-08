/*
 * qkernel.c - weighted robust location/scale statistics kernel (C11).
 *
 * Numerical-contract highlights:
 *   - permutation invariant (full sort of (x, w) pairs);
 *   - weights are normalized by their maximum positive weight before any
 *     accumulation, so multiplying every weight by a positive constant
 *     (however large or small) cannot overflow / underflow the totals;
 *   - all weight masses and cumulative distributions are accumulated in
 *     long double, preventing drift on 5e5 samples;
 *   - zero-weight samples are discarded before every computation, so even
 *     extreme observations at those indices carry no influence;
 *   - degenerate (over-half-identical) distributions yield mad == 0 and the
 *     Huber step safely returns the median instead of dividing by zero;
 *   - the trimmed mean keeps the exact fractional mass of boundary samples
 *     inside [alpha, 1-alpha], using long double interval arithmetic;
 *   - quantiles use the symmetric midpoint convention
 *     0.5 * (lower: F(x) >= q ; upper: F(x) > q), giving
 *     Q_q(-x) = -Q_{1-q}(x).
 */
#include <stddef.h>
#include <stdlib.h>
#include <math.h>

/* Error codes (mapped to ValueError / MemoryError by the Python wrapper). */
#define QK_OK              0
#define QK_ERR_EMPTY       1
#define QK_ERR_LENGTH      2
#define QK_ERR_NONFINITE_X 3
#define QK_ERR_BAD_WEIGHT  4   /* negative / NaN / non-finite weight */
#define QK_ERR_NO_MASS     5   /* all weights are zero */
#define QK_ERR_BAD_PARAM   6
#define QK_ERR_NOMEM       7

typedef struct {
    double x;
    double w;   /* individual normalized fraction w_i / max(w) */
} pair_t;

/* Introsort for pair_t, ordered by x. No NaNs survive validation. */

static void pair_swap(pair_t *a, pair_t *b) {
    pair_t t = *a;
    *a = *b;
    *b = t;
}

static void insertion_sort(pair_t *a, size_t n) {
    for (size_t i = 1; i < n; i++) {
        pair_t key = a[i];
        size_t j = i;
        while (j > 0 && a[j - 1].x > key.x) {
            a[j] = a[j - 1];
            j--;
        }
        a[j] = key;
    }
}

static void sift_down(pair_t *a, size_t root, size_t len) {
    size_t r = root;
    for (;;) {
        size_t child = 2 * r + 1;
        if (child >= len) break;
        if (child + 1 < len && a[child + 1].x > a[child].x) child++;
        if (a[r].x >= a[child].x) break;
        pair_swap(&a[r], &a[child]);
        r = child;
    }
}

static void heap_sort(pair_t *a, size_t n) {
    if (n < 2) return;
    for (size_t i = n / 2; i > 0; i--) sift_down(a, i - 1, n);
    for (size_t end = n - 1; end > 0; end--) {
        pair_swap(&a[0], &a[end]);
        sift_down(a, 0, end);
    }
}

static void introsort_impl(pair_t *a, size_t n, unsigned depth) {
    while (n > 16) {
        if (depth == 0) {                 /* worst-case guard -> O(n log n) */
            heap_sort(a, n);
            return;
        }
        depth--;
        /* median of three */
        size_t mid = n / 2;
        if (a[0].x > a[mid].x) pair_swap(&a[0], &a[mid]);
        if (a[0].x > a[n - 1].x) pair_swap(&a[0], &a[n - 1]);
        if (a[mid].x > a[n - 1].x) pair_swap(&a[mid], &a[n - 1]);
        double pivot = a[mid].x;
        pair_swap(&a[mid], &a[n - 2]);
        size_t i = 0, j = n - 2;
        for (;;) {
            while (a[++i].x < pivot) { /* skip */ }
            while (a[--j].x > pivot) { /* skip */ }
            if (i >= j) break;
            pair_swap(&a[i], &a[j]);
        }
        pair_swap(&a[i], &a[n - 2]);
        /* recurse into the smaller partition, loop on the larger */
        size_t left_n = i;
        size_t right_n = n - i - 1;
        if (left_n < right_n) {
            introsort_impl(a, left_n, depth);
            a += i + 1;
            n = right_n;
        } else {
            introsort_impl(a + i + 1, right_n, depth);
            n = left_n;
        }
    }
    insertion_sort(a, n);
}

static void pair_sort(pair_t *a, size_t n) {
    if (n < 2) return;
    unsigned depth = 0;
    size_t v = n;
    while (v > 1) { depth++; v >>= 1; }
    depth = depth * 2 + 1;
    introsort_impl(a, n, depth);
}

/* Merge adjacent equal-x pairs in place; returns the merged length. */
static size_t merge_equal(pair_t *a, size_t n) {
    if (n == 0) return 0;
    size_t out = 0;
    for (size_t i = 1; i < n; i++) {
        if (a[i].x == a[out].x) {
            a[out].w += a[i].w;
        } else {
            a[++out] = a[i];
        }
    }
    return out + 1;
}

/*
 * Symmetric-midpoint weighted quantile on merged pairs.
 * cdf[i] = cumulative mass fraction up to and including group i (double);
 * the running mass itself is accumulated in long double before conversion.
 * Lower quantile: first x with cdf >= q ; upper: first x with cdf > q.
 * q in [0, 1]; q == 0 / q == 1 hit the extremes directly.
 */
static double weighted_quantile(const pair_t *a, size_t m,
                                const double *cdf, double q) {
    if (q <= 0.0) return a[0].x;
    if (q >= 1.0) return a[m - 1].x;
    size_t lo = 0;
    while (lo < m && cdf[lo] < q) lo++;
    size_t up = 0;
    while (up < m && cdf[up] <= q) up++;
    if (lo == m) lo = m - 1;
    if (up == m) up = m - 1;
    if (lo == up) return a[lo].x;
    /* split the average to avoid overflow on |x| ~ 1e308 */
    return a[lo].x * 0.5 + a[up].x * 0.5;
}

int qkernel_summarize(const double *xs, const double *ws, size_t n,
                      const double *qs, size_t nq, double alpha, double huber_k,
                      double *out_q, double *out_median, double *out_mad,
                      double *out_trimmed, double *out_huber, size_t *out_neff) {
    if (n == 0) return QK_ERR_EMPTY;
    if (xs == NULL || ws == NULL ||
        out_median == NULL || out_mad == NULL ||
        out_trimmed == NULL || out_huber == NULL || out_neff == NULL)
        return QK_ERR_EMPTY;
    /* nq == 0 is valid: callers may request no quantile outputs. */
    if (!isfinite(alpha) || alpha < 0.0 || alpha >= 0.5) return QK_ERR_BAD_PARAM;
    if (!isfinite(huber_k) || huber_k <= 0.0) return QK_ERR_BAD_PARAM;
    for (size_t i = 0; i < nq; i++) {
        if (!isfinite(qs[i]) || qs[i] < 0.0 || qs[i] > 1.0)
            return QK_ERR_BAD_PARAM;
    }

    /* Validate every observation / weight up front. */
    double wmax = 0.0;
    for (size_t i = 0; i < n; i++) {
        if (!isfinite(xs[i])) return QK_ERR_NONFINITE_X;
        if (!isfinite(ws[i]) || ws[i] < 0.0) return QK_ERR_BAD_WEIGHT;
        if (ws[i] > wmax) wmax = ws[i];
    }
    if (!(wmax > 0.0)) return QK_ERR_NO_MASS;   /* all-zero weights */

    pair_t *pairs = (pair_t *)malloc(n * sizeof(pair_t));
    double *cdf = (double *)malloc(n * sizeof(double));
    pair_t *devs = NULL;
    if (pairs == NULL || cdf == NULL) {
        free(pairs);
        free(cdf);
        return QK_ERR_NOMEM;
    }

    /* Copy positive-weight samples, normalizing by the max weight. */
    size_t m = 0;
    double inv_max = 1.0 / wmax;
    for (size_t i = 0; i < n; i++) {
        if (ws[i] > 0.0) {
            pairs[m].x = xs[i];
            pairs[m].w = ws[i] * inv_max;
            m++;
        }
    }
    *out_neff = m;

    pair_sort(pairs, m);
    m = merge_equal(pairs, m);

    /* Total normalized mass and cumulative distribution (mass in long double,
       stored fractions in double). */
    long double total = 0.0L;
    for (size_t i = 0; i < m; i++) total += (long double)pairs[i].w;
    long double acc = 0.0L;
    for (size_t i = 0; i < m; i++) {
        acc += (long double)pairs[i].w;
        cdf[i] = (double)(acc / total);
    }
    cdf[m - 1] = 1.0;   /* pin the tail against round-off */

    /* Requested quantiles + median. */
    for (size_t i = 0; i < nq; i++)
        out_q[i] = weighted_quantile(pairs, m, cdf, qs[i]);
    double median = weighted_quantile(pairs, m, cdf, 0.5);
    *out_median = median;

    /* Weighted MAD: sort |x - median| with the original weights. */
    devs = (pair_t *)malloc(m * sizeof(pair_t));
    if (devs == NULL) {
        free(pairs);
        free(cdf);
        return QK_ERR_NOMEM;
    }
    for (size_t i = 0; i < m; i++) {
        devs[i].x = fabs(pairs[i].x - median);
        devs[i].w = pairs[i].w;
    }
    pair_sort(devs, m);
    size_t md = merge_equal(devs, m);
    long double dacc = 0.0L;
    for (size_t i = 0; i < md; i++) {
        dacc += (long double)devs[i].w;
        cdf[i] = (double)(dacc / total);
    }
    cdf[md - 1] = 1.0;
    double wmad = weighted_quantile(devs, md, cdf, 0.5);
    double mad = 1.4826 * wmad;
    *out_mad = mad;

    /*
     * Two-sided weighted trimmed mean with exact boundary mass.
     * Sample i spans cumulative interval [run, run + w_i]; keep the part
     * overlapping [alpha, 1-alpha] of the total mass, including fractional
     * boundary weights, so cuts landing inside repeated values stay exact.
     */
    long double lo_edge = (long double)alpha * total;
    long double hi_edge = (1.0L - (long double)alpha) * total;
    long double t_num = 0.0L, t_den = 0.0L, run = 0.0L;
    for (size_t i = 0; i < m; i++) {
        long double wi = (long double)pairs[i].w;
        long double seg_lo = run;
        long double seg_hi = run + wi;
        long double keep_lo = seg_lo > lo_edge ? seg_lo : lo_edge;
        long double keep_hi = seg_hi < hi_edge ? seg_hi : hi_edge;
        if (keep_hi > keep_lo) {
            long double part = keep_hi - keep_lo;
            t_num += (long double)pairs[i].x * part;
            t_den += part;
        }
        run = seg_hi;
    }
    if (t_den > 0.0L)
        *out_trimmed = (double)(t_num / t_den);
    else
        *out_trimmed = median;

    /*
     * Weighted Huber M-location, median start, fixed scale = mad.
     * Degenerate scale -> return median (no division by zero).
     */
    if (mad == 0.0) {
        *out_huber = median;
    } else {
        double mu = median;
        double s = mad;
        double tol = 1e-12 * (s > 1.0 ? s : 1.0);
        for (int it = 0; it < 100; it++) {
            double num = 0.0, den = 0.0;
            for (size_t i = 0; i < m; i++) {
                double r = fabs(pairs[i].x - mu) / s;
                double pw = (r <= huber_k) ? 1.0 : (huber_k / r);
                double c = pairs[i].w * pw;
                num += c * pairs[i].x;
                den += c;
            }
            double new_mu = num / den;
            if (fabs(new_mu - mu) <= tol) {
                mu = new_mu;
                break;
            }
            mu = new_mu;
        }
        *out_huber = mu;
    }

    free(devs);
    free(cdf);
    free(pairs);
    return QK_OK;
}
