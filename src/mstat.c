#include "mstat.h"
#include <math.h>
#include <stdlib.h>

/* Kahan compensated summation: keeps cumulative error near a few ulps
   regardless of row order, which is what the half-weight tie rule relies on. */
typedef struct {
    double s;
    double c;
} acc_t;

static inline void acc_add(acc_t *a, double x) {
    double y = x - a->c;
    double t = a->s + y;
    a->c = (t - a->s) - y;
    a->s = t;
}

typedef struct {
    double x;
    double w;
} pair_t;

static int pair_cmp_x(const void *pa, const void *pb) {
    double x = ((const pair_t *)pa)->x;
    double y = ((const pair_t *)pb)->x;
    return (x > y) - (x < y);
}

/* Weighted median of strictly ascending pairs whose weights are
   probabilities summing to one. A cumulative mass within four machine
   epsilons of one half is treated as an exact split. */
static double weighted_median(const pair_t *pairs, size_t g) {
    const double target = 0.5;
    const double tol = 4.0 * 2.220446049250313080847263336181640625e-16;
    acc_t cum = {0.0, 0.0};
    for (size_t j = 0; j < g; j++) {
        double prev = cum.s;
        acc_add(&cum, pairs[j].w);
        if (cum.s + tol < target)
            continue;
        if (fabs(cum.s - target) <= tol && j + 1 < g)
            return 0.5 * (pairs[j].x + pairs[j + 1].x);
        if (j > 0 && fabs(prev - target) <= tol)
            return 0.5 * (pairs[j - 1].x + pairs[j].x);
        return pairs[j].x;
    }
    return pairs[g - 1].x;
}

/* Collapse consecutive pairs sharing x, summing their weights in place.
   The input must already be sorted by x. Returns the distinct group count. */
static size_t aggregate_equal(pair_t *pairs, size_t n) {
    size_t g = 0;
    for (size_t i = 0; i < n; i++) {
        acc_t gacc = {0.0, 0.0};
        double x = pairs[i].x;
        acc_add(&gacc, pairs[i].w);
        size_t j = i + 1;
        while (j < n && pairs[j].x == x) {
            acc_add(&gacc, pairs[j].w);
            j++;
        }
        pairs[g].x = x;
        pairs[g].w = gacc.s;
        g++;
        i = j - 1;
    }
    return g;
}

int summary(const double *rows, size_t count, double k, double *output) {
    if (!rows || !output || !count || !isfinite(k) || k <= 0.0)
        return 0;

    pair_t *pairs = malloc(count * sizeof(*pairs));
    /* Per-group scratch reused for the Huber a-weights and the Tukey
       biweight b-weights. The MAD merge needs no extra storage, so the peak
       native footprint stays at this pair array plus one double array. */
    double *scratch = malloc(count * sizeof(*scratch));
    if (!pairs || !scratch) {
        free(pairs);
        free(scratch);
        return 0;
    }

    /* Validation pass: every row (including zero-weight rows) must be
       finite; negative weights are rejected; zero-weight rows only count
       toward the caller-visible row total. */
    size_t active = 0;
    acc_t wacc = {0.0, 0.0};
    for (size_t i = 0; i < count; i++) {
        double x = rows[2 * i];
        double w = rows[2 * i + 1];
        if (!isfinite(x) || !isfinite(w) || w < 0.0) {
            free(pairs);
            free(scratch);
            return 0;
        }
        if (w == 0.0)
            continue;
        pairs[active].x = x;
        pairs[active].w = w;
        acc_add(&wacc, w);
        active++;
    }
    if (!active || !isfinite(wacc.s) || wacc.s <= 0.0) {
        free(pairs);
        free(scratch);
        return 0;
    }
    const double total_w = wacc.s;

    qsort(pairs, active, sizeof(*pairs), pair_cmp_x);

    /* Aggregate equal readings (splitting or merging equal-value weights
       must not change any statistic) and normalize to probabilities so a
       common scaling of all weights cancels exactly. */
    size_t g = aggregate_equal(pairs, active);
    for (size_t j = 0; j < g; j++) {
        if (!isfinite(pairs[j].w)) {
            free(pairs);
            free(scratch);
            return 0;
        }
        pairs[j].w /= total_w;
    }

    /* Weighted mean and population standard deviation (residual form keeps
       huge baseline shifts from contaminating the sums). */
    acc_t mean_acc = {0.0, 0.0};
    for (size_t j = 0; j < g; j++)
        acc_add(&mean_acc, pairs[j].w * pairs[j].x);
    const double xbar = mean_acc.s;
    if (!isfinite(xbar))
        goto fail;
    acc_t var_acc = {0.0, 0.0};
    for (size_t j = 0; j < g; j++) {
        double r = pairs[j].x - xbar;
        acc_add(&var_acc, pairs[j].w * r * r);
    }
    if (!isfinite(var_acc.s) || var_acc.s < 0.0)
        goto fail;
    const double s0 = sqrt(var_acc.s);

    /* Weighted median. */
    const double median = weighted_median(pairs, g);
    if (!isfinite(median))
        goto fail;

    /* Weighted MAD of |x - median|, without a normal-consistency factor.
       The readings are already sorted, so distances on the median's left
       increase walking toward index 0 and distances on its right increase
       walking toward g-1. A two-pointer merge of those two tails yields the
       global ascending distance order in linear time, so no extra sort is
       needed and the pair buffer (values + probabilities) stays intact for
       the Huber/Tukey passes. */
    const double eps = 2.220446049250313080847263336181640625e-16;
    const double tol = 4.0 * eps;
    size_t eq_lo = 0;
    while (eq_lo < g && pairs[eq_lo].x < median)
        eq_lo++;
    size_t eq_hi = eq_lo;
    while (eq_hi < g && pairs[eq_hi].x == median)
        eq_hi++;

    acc_t zero_mass = {0.0, 0.0};
    for (size_t j = eq_lo; j < eq_hi; j++)
        acc_add(&zero_mass, pairs[j].w);

    /* MAD is zero only when the mass at distance zero strictly exceeds one
       half. If it is exactly one half, the median interval of the distances
       is [0, next distance] and its midpoint must be returned, so the merge
       below always runs unless the strict-majority case holds. */
    double mad = 0.0;
    if (zero_mass.s > 0.5 + tol) {
        mad = 0.0;
    } else {
        /* lp points one past the next unconsumed left group (so the next
           left distance is median - pairs[lp-1].x); rp is the next right
           group index. cum tracks mass at or below the current distance. */
        size_t lp = eq_lo;
        size_t rp = eq_hi;
        acc_t cum = zero_mass;
        int found = 0;
        /* Exact half split whose lower endpoint is distance zero. */
        if (fabs(zero_mass.s - 0.5) <= tol && (lp > 0 || rp < g)) {
            double ndl = (lp > 0) ? median - pairs[lp - 1].x : INFINITY;
            double ndr = (rp < g) ? pairs[rp].x - median : INFINITY;
            mad = 0.5 * fmin(ndl, ndr);
            found = 1;
        }
        while (!found && (lp > 0 || rp < g)) {
            double dl = (lp > 0) ? median - pairs[lp - 1].x : INFINITY;
            double dr = (rp < g) ? pairs[rp].x - median : INFINITY;
            double d = fmin(dl, dr);
            if (dl == d) {
                acc_add(&cum, pairs[lp - 1].w);
                lp--;
            }
            if (dr == d) {
                acc_add(&cum, pairs[rp].w);
                rp++;
            }
            if (cum.s + tol < 0.5)
                continue;
            if (fabs(cum.s - 0.5) <= tol && (lp > 0 || rp < g)) {
                /* Exact split: midpoint with the next larger distance. */
                double ndl = (lp > 0) ? median - pairs[lp - 1].x : INFINITY;
                double ndr = (rp < g) ? pairs[rp].x - median : INFINITY;
                mad = 0.5 * (d + fmin(ndl, ndr));
            } else {
                mad = d;
            }
            found = 1;
            break;
        }
        if (!found)
            mad = 0.0;
    }
    if (!isfinite(mad) || mad < 0.0)
        goto fail;

    double huber_loc, huber_sig, out_frac, ratio, tukey_loc, tukey_sig;

    if (mad == 0.0) {
        /* Degenerate sample: more than half of the positive weight sits on
           the median. Both robust locations collapse to the median, both
           scales are zero and the scale ratio is undefined. */
        huber_loc = median;
        huber_sig = 0.0;
        tukey_loc = median;
        tukey_sig = 0.0;
        acc_t out_acc = {0.0, 0.0};
        for (size_t j = 0; j < g; j++) {
            if (pairs[j].x != median)
                acc_add(&out_acc, pairs[j].w);
        }
        out_frac = out_acc.s;
        ratio = NAN;
    } else {
        /* A positive MAD implies the sample is not constant, so the
           ordinary population standard deviation must be positive too. */
        if (!(s0 > 0.0))
            goto fail;

        /* Huber joint M-estimate via the stated IRWLS fixed point. */
        const double bk = k * k * (0.125 + 0.125 / (1.0 + k));
        if (!isfinite(bk) || bk <= 0.0)
            goto fail;
        double mu = median;
        double sig = mad;
        const double eps = 2.220446049250313080847263336181640625e-16;
        for (int it = 0; it < 200; it++) {
            acc_t pa = {0.0, 0.0};
            acc_t pax = {0.0, 0.0};
            for (size_t j = 0; j < g; j++) {
                double z = (pairs[j].x - mu) / sig;
                double az = fabs(z);
                double a = (az == 0.0) ? 1.0 : fmin(1.0, k / az);
                scratch[j] = a;
                double pap = pairs[j].w * a;
                acc_add(&pa, pap);
                acc_add(&pax, pap * pairs[j].x);
            }
            if (!(pa.s > 0.0) || !isfinite(pa.s) || !isfinite(pax.s))
                goto fail;
            double nmu = pax.s / pa.s;
            acc_t qacc = {0.0, 0.0};
            for (size_t j = 0; j < g; j++) {
                double r = pairs[j].x - nmu;
                acc_add(&qacc,
                        pairs[j].w * scratch[j] * scratch[j] * r * r);
            }
            if (!isfinite(qacc.s) || qacc.s < 0.0)
                goto fail;
            double nsig = sqrt(qacc.s / bk);
            if (!isfinite(nmu) || !isfinite(nsig) || nsig <= 0.0)
                goto fail;
            int mu_done = fabs(nmu - mu) <=
                          4.0 * eps * fmax(1.0, fmax(fabs(mu), fabs(nmu)));
            int sig_done = fabs(nsig - sig) <=
                           4.0 * eps * fmax(sig, nsig);
            mu = nmu;
            sig = nsig;
            if (mu_done && sig_done)
                break;
        }
        huber_loc = mu;
        huber_sig = sig;

        /* Outlier mass strictly beyond +/- k sigma; points within a few
           ulps of the boundary are treated as lying on it. */
        acc_t out_acc = {0.0, 0.0};
        for (size_t j = 0; j < g; j++) {
            double z = fabs((pairs[j].x - mu) / sig);
            double slack = 4.0 * eps * fmax(k, z);
            if (z > k + slack)
                acc_add(&out_acc, pairs[j].w);
        }
        if (!isfinite(out_acc.s) || out_acc.s < 0.0 ||
            out_acc.s > 1.0 + 4.0 * eps)
            goto fail;
        out_frac = out_acc.s;
        ratio = sig / s0;
        if (!isfinite(ratio))
            goto fail;

        /* Tukey biweight location along the specified trajectory starting
           at the weighted median, then the biweight RMS scale at theta. */
        const double c = 4.685 * mad;
        if (!isfinite(c) || c <= 0.0)
            goto fail;
        double theta = median;
        const double tol_t = 2.0e-13 * mad;
        for (int it = 0; it < 256; it++) {
            acc_t den = {0.0, 0.0};
            acc_t num = {0.0, 0.0};
            for (size_t j = 0; j < g; j++) {
                double u = (pairs[j].x - theta) / c;
                double b = 0.0;
                if (fabs(u) < 1.0) {
                    double q = 1.0 - u * u;
                    b = q * q;
                }
                scratch[j] = b;
                double pb = pairs[j].w * b;
                acc_add(&den, pb);
                acc_add(&num, pb * pairs[j].x);
            }
            if (!(den.s > 0.0) || !isfinite(den.s) || !isfinite(num.s))
                goto fail;
            double ntheta = num.s / den.s;
            if (!isfinite(ntheta))
                goto fail;
            int done = fabs(ntheta - theta) <= tol_t;
            theta = ntheta;
            if (done)
                break;
        }
        tukey_loc = theta;
        acc_t tden = {0.0, 0.0};
        acc_t tnum = {0.0, 0.0};
        for (size_t j = 0; j < g; j++) {
            double u = (pairs[j].x - theta) / c;
            double b = 0.0;
            if (fabs(u) < 1.0) {
                double q = 1.0 - u * u;
                b = q * q;
            }
            double pb = pairs[j].w * b;
            double r = pairs[j].x - theta;
            acc_add(&tden, pb);
            acc_add(&tnum, pb * r * r);
        }
        if (!(tden.s > 0.0) || !isfinite(tden.s) ||
            !isfinite(tnum.s) || tnum.s < 0.0)
            goto fail;
        tukey_sig = sqrt(tnum.s / tden.s);
        if (!isfinite(tukey_sig))
            goto fail;
    }

    output[0] = median;
    output[1] = mad;
    output[2] = huber_loc;
    output[3] = huber_sig;
    output[4] = out_frac;
    output[5] = ratio;
    output[6] = tukey_loc;
    output[7] = tukey_sig;

    /* Every defined result must stay inside the finite binary64 range;
       index 5 (the scale ratio) is allowed to be NaN in the degenerate case. */
    for (int i = 0; i < 8; i++) {
        if (i != 5 && !isfinite(output[i]))
            goto fail;
    }
    if (isfinite(output[5]) && output[5] < 0.0)
        goto fail;

    free(pairs);
    free(scratch);
    return (int)active;

fail:
    free(pairs);
    free(scratch);
    return 0;
}
