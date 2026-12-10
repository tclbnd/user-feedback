#include "evt.h"
#include <float.h>
#include <math.h>
#include <stdlib.h>

/*
 * Weighted peaks-over-threshold audit.
 *
 * The tail is selected by cumulative weight, not by row count.  Tied
 * observations at a threshold share one inclusion fraction so that the
 * effective tail mass equals exactly the requested fraction of the total
 * positive weight.  Zero-weight rows never influence any statistic.
 */

typedef struct { double x, w; } pair_t;

static int descending(const void *first, const void *second) {
    const double a = ((const pair_t *)first)->x;
    const double b = ((const pair_t *)second)->x;
    return (a < b) - (a > b);
}

static inline void kahan(double *sum, double *comp, double value) {
    double y = value - *comp;
    double t = *sum + y;
    *comp = (t - *sum) - y;
    *sum = t;
}

/* Cumulative weight within ~4 ulps of the target is treated as on target. */
static inline int target_reached(double cumulative, double target) {
    if (cumulative >= target) return 1;
    double scale = fabs(target) > fabs(cumulative) ? fabs(target)
                                                   : fabs(cumulative);
    return scale > 0.0 && (target - cumulative) <= 4.0 * DBL_EPSILON * scale;
}

int evt_audit_buffer(const double *rows, size_t n, double f, double period,
                     size_t shard, evt_result *out) {
    if (!rows || !out || !n || n > SIZE_MAX / (2 * sizeof(double)) ||
        !(f > 0.0 && f < 1.0) || !(period > 1.0) || !shard) {
        return 1;
    }

    pair_t *ordered = (pair_t *)malloc(n * sizeof(pair_t));
    if (!ordered) return 1;

    /* Validate in shard-sized batches; zero-weight rows are dropped here. */
    size_t positive = 0;
    double max_weight = 0.0;
    for (size_t base = 0; base < n;) {
        size_t stop = n - base < shard ? n : base + shard;
        for (size_t i = base; i < stop; ++i) {
            double x = rows[2 * i];
            double w = rows[2 * i + 1];
            if (!isfinite(x) || x <= 0.0 || !isfinite(w) || w < 0.0) {
                free(ordered);
                return 1;
            }
            if (w == 0.0) continue; /* legal, but never drives a statistic */
            ordered[positive].x = x;
            ordered[positive].w = w;
            if (w > max_weight) max_weight = w;
            ++positive;
        }
        base = stop; /* avoid any base + shard wraparound on huge shards */
    }
    if (!positive) {
        free(ordered);
        return 1;
    }

    /*
     * Normalize weights by their maximum.  Scaling every weight by the same
     * positive factor changes no statistic and keeps cumulative sums inside
     * the representable range regardless of the input magnitudes.
     */
    for (size_t i = 0; i < positive; ++i) ordered[i].w /= max_weight;

    qsort(ordered, positive, sizeof(pair_t), descending);

    /*
     * Cumulative weights use Kahan summation.  The total weight is measured
     * first so the three target masses (f, f/2, f/4) are known; a second
     * descending scan then captures every quantile boundary in passing, so
     * no per-row cumulative array needs to be retained.
     */
    double sum = 0.0, comp = 0.0;
    for (size_t j = 0; j < positive; ++j) kahan(&sum, &comp, ordered[j].w);
    double total_weight = sum;
    double targets[3] = {f * total_weight, 0.5 * f * total_weight,
                         0.25 * f * total_weight};
    double quantiles[3] = {0.0, 0.0, 0.0};
    size_t hit[3] = {0, 0, 0};

    sum = 0.0;
    comp = 0.0;
    int pending = 3;
    for (size_t j = 0; j < positive && pending; ++j) {
        kahan(&sum, &comp, ordered[j].w);
        for (int q = 0; q < 3; ++q) {
            if (hit[q] == 0 && target_reached(sum, targets[q])) {
                hit[q] = j + 1;
                quantiles[q] = ordered[j].x; /* threshold is observed value */
                --pending;
            }
        }
    }
    if (!hit[0] || !hit[1] || !hit[2]) { /* defensive: positive weights */
        free(ordered);
        return 1;
    }

    double u = quantiles[0];

    /* Tie group straddling the f-quantile boundary. */
    size_t lo = hit[0] - 1;
    while (lo > 0 && ordered[lo - 1].x == u) --lo;
    size_t hi = hit[0]; /* first index past the tie group */
    while (hi < positive && ordered[hi].x == u) ++hi;

    /* Cumulative weight strictly below the tie group and the group's mass. */
    double csum = 0.0, ccomp = 0.0;
    for (size_t j = 0; j < lo; ++j) kahan(&csum, &ccomp, ordered[j].w);
    double below_tie = csum;
    double tie_mass = 0.0;
    for (size_t j = lo; j < hi; ++j) kahan(&tie_mass, &ccomp, ordered[j].w);
    double r = (targets[0] - below_tie) / tie_mass; /* shared inclusion fraction */

    /*
     * Tail statistics with normalized tail weights a_i = inclusion / (f W).
     * Observations are scaled by x_max while accumulating so that no
     * intermediate product can overflow even at extreme magnitudes.
     */
    double x_max = ordered[0].x;
    double acc_e = 0.0, comp_e = 0.0;
    double acc_m1 = 0.0, comp_m1 = 0.0;
    double acc_m2 = 0.0, comp_m2 = 0.0;
    double log_u = log(u);

    for (size_t j = 0; j < hi; ++j) {
        double x = ordered[j].x;
        double w = ordered[j].w;
        double inclusion;
        if (j < hit[0] - 1) {
            inclusion = w; /* strictly above the threshold: full weight */
        } else if (j >= lo && j < hi) {
            inclusion = w * r; /* tied at the threshold: shared fraction */
        } else {
            inclusion = 0.0; /* below the threshold */
        }
        if (inclusion == 0.0) continue;
        double a = inclusion / targets[0];
        double d = (x - u) / x_max;
        kahan(&acc_e, &comp_e, a * d);
        double z = log(x) - log_u;
        kahan(&acc_m1, &comp_m1, a * z);
        kahan(&acc_m2, &comp_m2, a * z * z);
    }

    double mean = acc_e * x_max;
    double ratio = mean / u;
    double m1 = acc_m1;
    double m2 = acc_m2;

    /* Dekkers-Einmahl-de Haan moment shape estimator. */
    double moment = NAN;
    if (m2 > 0.0) {
        double variance = m2 - m1 * m1;
        if (variance > 0.0) {
            double denom = 1.0 - (m1 * m1) / m2;
            if (denom > 0.0) moment = m1 + 1.0 - 0.5 / denom;
        }
    }

    /* Pickands estimator from the f/4 and f/2 quantiles. */
    double pickands = NAN;
    double gap1 = quantiles[2] - quantiles[1]; /* U(f/4) - U(f/2) */
    double gap2 = quantiles[1] - u;            /* U(f/2) - U(f)   */
    if (gap1 > 0.0 && gap2 > 0.0) {
        pickands = (log(gap1) - log(gap2)) / log(2.0);
    }

    /* Conditional GPD return level at probability 1 - 1/T. */
    double level;
    if (mean == 0.0) {
        level = u;
    } else if (isnan(moment) || moment >= 1.0) {
        level = NAN;
    } else {
        double sigma = mean * (1.0 - moment);
        if (moment == 0.0) {
            level = u + sigma * log(period);
        } else {
            double growth = expm1(moment * log(period)) / moment;
            if (!isfinite(growth)) {
                free(ordered);
                return 1;
            }
            level = u + sigma * growth;
        }
    }

    /*
     * Finite mathematical results beyond the float64 range reject the input.
     * NaN is an intentional "not estimable" marker for the nullable fields;
     * the four required statistics must always be finite.
     */
    if (!isfinite(u) || !isfinite(mean) || !isfinite(ratio) || !isfinite(m1) ||
        isinf(level) || isinf(moment) || isinf(pickands)) {
        free(ordered);
        return 1;
    }

    *out = (evt_result){n, positive, u, mean, ratio, m1, moment, pickands,
                        level};
    free(ordered);
    return 0;
}
