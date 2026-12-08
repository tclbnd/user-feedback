#include "ekernel.h"

#include <math.h>

/*
 * Numerical strategy
 * ------------------
 * The naive "sum of powers" formula E[x^2] - E[x]^2 catastrophically cancels
 * whenever the observations carry a large common baseline (e.g. ~1e10): the
 * two huge sums lose all significant digits in the subtraction and can even
 * produce a negative variance.
 *
 * We instead use the *weighted Welford* online update.  Only differences
 * (x - mean) are ever formed, both of which are close in magnitude, so the
 * subtraction is exact (Sterbenz) and no cancellation occurs regardless of how
 * large the common offset is.
 *
 * Let d = 2^(-gap/half_life) be the decay applied to the accumulated weight of
 * all previous samples during the inter-arrival gap `gap`, a = d * W the decayed
 * previous weight mass, and W_new = a + 1 the weight mass after folding in the
 * new unit-weight sample.  Then, with dx = x - mean_x_old, dy = y - mean_y_old
 * and factor = a / W_new:
 *
 *     mean_x <- mean_x + dx / W_new
 *     Cxx    <- d * Cxx + dx * dx * factor
 *     Cxy    <- d * Cxy + dx * dy * factor
 *     Cyy    <- d * Cyy + dy * dy * factor
 *     W2     <- d * d * W2 + 1          (sum of squared weights, for n_eff)
 *     W      <- W_new
 *
 * where Cxx/Cxy/Cyy are the weight-summed (biased) co-moments about the current
 * means.  This recursion is algebraically identical to the batch definition
 * w_i = 2^(-(T - t_i)/half_life) but stable and fully streaming.
 *
 * A very large inter-arrival gap makes d (and therefore a) underflow to 0,
 * which cleanly resets the state to just the new sample -- no division by zero
 * or NaN.  Multiple samples sharing a timestamp simply have gap == 0 => d == 1,
 * degenerating to the ordinary reliability-weighted (unbiased) sample moments.
 */

/* Whether the reliability weight mass W - W2/W is too small to estimate a
 * variance: for a single effective sample it is exactly zero, and for a
 * vanishing tail it becomes ill-conditioned. */
static int denom_degenerate(double W, double W2) {
    double mean_w2 = W2 / W;
    double denom = W - mean_w2;
    return (denom <= 1e-15 * W) || (denom <= 0.0);
}

int ekernel_ewm(const double *ts, const double *xs, const double *ys,
                size_t n, double half_life, double *out7) {
    if (ts == NULL || xs == NULL || ys == NULL || out7 == NULL) {
        return EWM_ERR_NULL;
    }
    if (n == 0) {
        return EWM_ERR_N;
    }
    if (!isfinite(half_life) || half_life <= 0.0) {
        return EWM_ERR_HALFLIFE;
    }

    /* Validate the first sample and seed the recursion. */
    {
        double t0 = ts[0], x0 = xs[0], y0 = ys[0];
        if (!isfinite(t0) || !isfinite(x0) || !isfinite(y0)) {
            return EWM_ERR_NONFINITE;
        }
    }

    /*
     * Work in a frame shifted by the first observation.  x and mx are then both
     * O(variation), never O(baseline), so (x - mx) is an exact difference of
     * nearby quantities even when the raw samples sit on a ~1e10 (or larger)
     * common offset.  var/cov/corr are translation-invariant, so the shift only
     * affects the reported mean, which we add back at the end.
     */
    double ox = xs[0];
    double oy = ys[0];

    double W = 1.0;
    double W2 = 1.0;
    double mx = 0.0; /* mean of (x - ox) */
    double my = 0.0; /* mean of (y - oy) */
    double Cxx = 0.0;
    double Cxy = 0.0;
    double Cyy = 0.0;
    double t_prev = ts[0];

    for (size_t i = 1; i < n; ++i) {
        double t = ts[i];
        double x = xs[i];
        double y = ys[i];
        if (!isfinite(t) || !isfinite(x) || !isfinite(y)) {
            return EWM_ERR_NONFINITE;
        }
        if (t < t_prev) {
            return EWM_ERR_ORDER;
        }

        /* Consecutive difference: exact for nearby large timestamps, hence
         * invariant to a constant offset applied to the whole timeline. */
        double gap = t - t_prev;
        double d = exp2(-gap / half_life); /* in (0, 1] */

        double a = d * W;
        double W_new = a + 1.0;
        double dx = (x - ox) - mx;
        double dy = (y - oy) - my;
        double factor = a / W_new;

        mx += dx / W_new;
        my += dy / W_new;

        Cxx = d * Cxx + dx * dx * factor;
        Cxy = d * Cxy + dx * dy * factor;
        Cyy = d * Cyy + dy * dy * factor;

        W2 = d * d * W2 + 1.0;
        W = W_new;
        t_prev = t;
    }

    int degenerate = denom_degenerate(W, W2);
    double denom = W - W2 / W;

    double vx = 0.0, vy = 0.0, cxy = 0.0, corr = 0.0;
    if (!degenerate) {
        vx = Cxx / denom;
        vy = Cyy / denom;
        cxy = Cxy / denom;
        /* Numerical noise must never surface as a negative variance. */
        if (vx < 0.0) vx = 0.0;
        if (vy < 0.0) vy = 0.0;
        if (vx > 0.0 && vy > 0.0) {
            corr = cxy / sqrt(vx * vy);
            /* Clamp to the mathematically valid correlation range. */
            if (corr > 1.0) corr = 1.0;
            else if (corr < -1.0) corr = -1.0;
        }
    }

    double n_eff = (W * W) / W2;
    if (!(n_eff >= 1.0)) n_eff = 1.0; /* also catches NaN from impossible states */

    out7[0] = mx + ox; /* restore the true mean from the shifted frame */
    out7[1] = my + oy;
    out7[2] = vx;
    out7[3] = vy;
    out7[4] = cxy;
    out7[5] = corr;
    out7[6] = n_eff;
    return EWM_OK;
}
