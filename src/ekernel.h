#ifndef EKERNEL_H
#define EKERNEL_H

#include <stddef.h>

/* Status codes returned by ekernel_ewm. */
#define EWM_OK             0   /* success                                  */
#define EWM_ERR_NULL      -1   /* a required pointer argument was NULL      */
#define EWM_ERR_N         -2   /* invalid sample count (n == 0)             */
#define EWM_ERR_NONFINITE -3   /* NaN / +/-Inf encountered in the inputs    */
#define EWM_ERR_ORDER     -4   /* timestamp regressed: ts[i] < ts[i-1]      */
#define EWM_ERR_HALFLIFE  -5   /* half_life not finite or <= 0              */

/*
 * Non-uniform continuous-time exponentially-decayed online statistics.
 *
 * The decay weight of sample i, relative to the last timestamp T = ts[n-1],
 * is w_i = 2^(-(T - t_i) / half_life).  The computation is performed as an
 * online recursion that consumes the *consecutive* inter-arrival gaps, so it
 * is exactly translation invariant with respect to a constant offset applied
 * to all timestamps (consecutive differences of nearby large values are
 * exact by Sterbenz's lemma).
 *
 * out7 receives, in order:
 *   [0] mean_x  [1] mean_y
 *   [2] var_x   [3] var_y
 *   [4] cov_xy  [5] corr_xy  [6] n_eff
 *
 * Returns EWM_OK on success, one of the negative codes above on rejection.
 * On any error, out7 is left untouched.
 */
int ekernel_ewm(const double *ts, const double *xs, const double *ys,
                size_t n, double half_life, double *out7);

#endif /* EKERNEL_H */
