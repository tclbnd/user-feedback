#include "evt.h"
#include <float.h>
#include <math.h>
#include <stdlib.h>

/* Weighted peaks-over-threshold analysis.
 *
 * The buffer holds n interleaved (value, weight) pairs.  Legal zero-weight
 * rows are validated but excluded from every mathematical result.  Positive
 * pairs are compacted to the front and sorted by descending value in place,
 * so a 500k-row batch needs no extra large allocation.
 *
 * Weighted quantile U(p): walk equal-value groups from the largest value
 * down; U(p) is the group at which the normalized cumulative weight first
 * reaches p*W.  All rows tied at U(p) share one inclusion fraction, which
 * makes the effective tail weight exactly p*W.  The fraction itself carries
 * zero weight in the excess functionals because every tail function used
 * here vanishes at the threshold.
 */

typedef struct {
    double sum;
    double correction;
} kahan_t;

static void kahan_init(kahan_t *k) { k->sum = 0.0; k->correction = 0.0; }

static void kahan_add(kahan_t *k, double x) {
    double y = x - k->correction;
    double t = k->sum + y;
    k->correction = (t - k->sum) - y;
    k->sum = t;
}

static int cmp_value_desc(const void *first, const void *second) {
    const double a = *(const double *)first;
    const double b = *(const double *)second;
    return (a < b) - (a > b);
}

/* Cumulative weight has reached the target, honoring the sanctioned slack of
 * about four float64 relative-epsilon units caused by input rescaling
 * rounding.  Both arguments are normalized weights, but the tolerance is
 * relative so it is invariant under further weight magnification. */
static int weight_reached(double cumulative, double target) {
    double scale = fabs(cumulative);
    double other = fabs(target);
    if (other > scale) scale = other;
    double slack = 4.0 * DBL_EPSILON * scale;
    return cumulative + slack >= target;
}

/* Stable ln(x/u): the log1p form preserves tiny relative gaps between close
 * values even after a huge multiplicative unit scaling; the separated form
 * stays finite when x/u itself would overflow. */
static double log_ratio(double x, double u) {
    double gap = x - u;
    if (x < 2.0 * u) return log1p(gap / u);
    return log(x) - log(u);
}

int evt_audit_buffer(double *rows, size_t n, double f, double period,
                     size_t shard, evt_result *out) {
    (void)shard; /* sharding only batches input; the whole batch is analyzed */
    if (!rows || !out || n == 0 || shard == 0) return 1;
    if (n > SIZE_MAX / (2 * sizeof(double))) return 1;
    if (!isfinite(f) || f <= 0.0 || f >= 1.0) return 1;
    if (!isfinite(period) || period <= 1.0) return 1;

    /* Validate every row first: zero-weight rows must themselves be legal.
     * Compact positive-weight pairs into the prefix while scanning. */
    size_t positive = 0;
    double wmax = 0.0;
    for (size_t i = 0; i < n; ++i) {
        double x = rows[2 * i];
        double w = rows[2 * i + 1];
        if (!isfinite(x) || x <= 0.0 || !isfinite(w) || w < 0.0) return 1;
        if (w == 0.0) continue;
        if (w > wmax) wmax = w;
        double *dst = rows + 2 * positive;
        dst[0] = x;
        dst[1] = w;
        ++positive;
    }
    if (positive == 0) return 1; /* all weights zero */

    /* Normalize every compacted weight by the largest positive weight, in
     * place, and accumulate the normalized total W.  Uniform weight
     * multiplication cancels in these ratios and no sum can overflow
     * regardless of the weight magnitude.  The stored ratio is the same
     * rounded value a repeated division would produce. */
    kahan_t total_norm;
    kahan_init(&total_norm);
    for (size_t i = 0; i < positive; ++i) {
        rows[2 * i + 1] /= wmax;
        kahan_add(&total_norm, rows[2 * i + 1]);
    }
    double W = total_norm.sum;

    qsort(rows, positive, 2 * sizeof(double), cmp_value_desc);

    /* Targets for f/4, f/2 and f, in ascending order (encountered from the
     * largest value downward in that same order). */
    double q[3] = { f * 0.25, f * 0.5, f };
    double target[3];
    for (int j = 0; j < 3; ++j) target[j] = q[j] * W;

    double ut[3] = { NAN, NAN, NAN };
    size_t next_target = 0;
    kahan_t cumulative;
    kahan_init(&cumulative);

    size_t i = 0;
    while (i < positive) {
        double group_x = rows[2 * i];
        kahan_t group_weight;
        kahan_init(&group_weight);
        while (i < positive && rows[2 * i] == group_x) {
            kahan_add(&group_weight, rows[2 * i + 1]);
            ++i;
        }
        kahan_add(&cumulative, group_weight.sum);
        while (next_target < 3 &&
               weight_reached(cumulative.sum, target[next_target])) {
            ut[next_target] = group_x;
            ++next_target;
        }
    }
    if (next_target != 3 || !isfinite(ut[2])) return 1;

    const double u = ut[2]; /* U(f): threshold stays the original observed value */
    const double tail_mass = target[2]; /* f * W == effective normalized tail weight */

    /* Aggregate the U(f) tail.  Only groups strictly above u carry full
     * weight; the tied threshold group shares the residual fraction and its
     * excess/log-excess contributions are identically zero.  Coefficients
     * are group normalized weights divided by fW, i.e. the sum of a_i. */
    kahan_t excess_acc, hill1_acc, hill2_acc;
    kahan_init(&excess_acc);
    kahan_init(&hill1_acc);
    kahan_init(&hill2_acc);

    i = 0;
    while (i < positive) {
        double group_x = rows[2 * i];
        if (!(group_x > u)) break; /* sorted descending: threshold group reached */
        kahan_t group_weight;
        kahan_init(&group_weight);
        while (i < positive && rows[2 * i] == group_x) {
            kahan_add(&group_weight, rows[2 * i + 1]);
            ++i;
        }
        double coefficient = group_weight.sum / tail_mass;
        double excess = group_x - u;
        double log_excess = log_ratio(group_x, u);
        kahan_add(&excess_acc, coefficient * excess);
        kahan_add(&hill1_acc, coefficient * log_excess);
        kahan_add(&hill2_acc, coefficient * log_excess * log_excess);
    }

    const double mean_excess = excess_acc.sum;
    const double hill = hill1_acc.sum;
    const double m2 = hill2_acc.sum;
    const double excess_ratio = mean_excess / u;

    /* Dekkers-Einmahl-de Haan moment shape estimator.  Null when M2 is zero
     * or the weighted log-excess variance M2 - M1^2 collapses to zero. */
    double moment = NAN;
    if (m2 != 0.0) {
        double m1_squared_over_m2 = hill * hill / m2;
        double denominator = 1.0 - m1_squared_over_m2;
        double log_variance = m2 - hill * hill;
        if (denominator > 0.0 && log_variance > 0.0) {
            moment = hill + 1.0 - 0.5 / denominator;
        }
    }
    if (!isnan(moment) && !isfinite(moment)) return 1;

    /* Pickands estimator from U(f/4), U(f/2), U(f).  Both spacings must be
     * strictly positive. */
    double pickands = NAN;
    double spacing_high = ut[0] - ut[1]; /* U(f/4) - U(f/2) */
    double spacing_low = ut[1] - u;      /* U(f/2) - U(f)   */
    if (spacing_high > 0.0 && spacing_low > 0.0)
        pickands = (log(spacing_high) - log(spacing_low)) / log(2.0);
    if (!isnan(pickands) && !isfinite(pickands)) return 1;

    /* Conditional return level of the fitted generalized Pareto tail.
     * e == 0 is the degenerate tail: the level is the threshold itself.
     * Missing xi or xi >= 1 makes the level undefined (null). */
    double return_level = NAN;
    if (mean_excess == 0.0) {
        return_level = u;
    } else if (isfinite(moment) && moment < 1.0) {
        const double log_period = log(period);
        double factor; /* h such that level = u + e * h */
        if (moment == 0.0) {
            factor = log_period; /* sigma = e*(1-0) = e */
        } else if (moment > 0.0) {
            /* h = (1-xi) * expm1(xi*lnT) / xi; xi in (0,1) here. */
            factor = (1.0 - moment) * expm1(moment * log_period) / moment;
        } else {
            /* xi = -a < 0: h = (1 + 1/a) * (1 - T^(-a))
             *                 = q + q/a with q = -expm1(-a lnT).
             * The split avoids overflow when |xi| is extreme. */
            double a = -moment;
            double q = -expm1(-a * log_period);
            double q_over_a = q / a;
            factor = q + q_over_a;
        }
        return_level = u + mean_excess * factor;
    }
    if (!isnan(return_level) && !isfinite(return_level)) return 1;

    /* The four level/excess/hill quantities are required finite outputs;
     * an overflow means the finite mathematical result is outside float64
     * and the input must be rejected rather than reported as infinity. */
    if (!isfinite(u) || !isfinite(mean_excess) ||
        !isfinite(excess_ratio) || !isfinite(hill))
        return 1;

    *out = (evt_result){ n, positive, u, mean_excess, excess_ratio, hill,
                         moment, pickands, return_level };
    return 0;
}
