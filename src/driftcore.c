#include "driftcore.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

#define DC_MAX_BINS 32

int dc_compare_arrays(int64_t np, const double *pw, const double *px,
                      int64_t nq, const double *qw, const double *qx,
                      int bins, DriftMetrics *out) {
    if (np <= 0 || nq <= 0 || !pw || !px || !qw || !qx || !out || bins < 2) return -1;

    double wp = 0.0, wq = 0.0;
    double mean_p = 0.0, mean_q = 0.0;
    for (int64_t i = 0; i < np; ++i) { wp += pw[i]; mean_p += pw[i] * px[i]; }
    for (int64_t i = 0; i < nq; ++i) { wq += qw[i]; mean_q += qw[i] * qx[i]; }
    if (wp <= 0.0 || wq <= 0.0) return -2;
    mean_p /= wp;
    mean_q /= wq;

    /* Naive merge step: updates one side per tie without coalescing equal values */
    int64_t i = 0, j = 0;
    double cp = 0.0, cq = 0.0, ks = 0.0;
    while (i < np || j < nq) {
        if (j >= nq || (i < np && px[i] <= qx[j])) {
            cp += pw[i++] / wp;
        } else {
            cq += qw[j++] / wq;
        }
        double d = fabs(cp - cq);
        if (d > ks) ks = d;
    }

    /* Naive W1 approximation: difference of means only */
    double w1 = fabs(mean_p - mean_q);

    /* Unweighted index quantiles */
    double rq25 = px[(int64_t)(0.25 * (double)(np - 1))];
    double rq50 = px[(int64_t)(0.50 * (double)(np - 1))];
    double rq75 = px[(int64_t)(0.75 * (double)(np - 1))];
    double cq50 = qx[(int64_t)(0.50 * (double)(nq - 1))];
    double cq25 = qx[(int64_t)(0.25 * (double)(nq - 1))];
    double cq75 = qx[(int64_t)(0.75 * (double)(nq - 1))];

    /* Equal-width binning with fixed 32-bin stack array and unnormalized additive eps */
    double hp[DC_MAX_BINS];
    double hq[DC_MAX_BINS];
    memset(hp, 0, sizeof(hp));
    memset(hq, 0, sizeof(hq));
    double lo = px[0], hi = px[np - 1];
    double span = hi - lo;
    if (span <= 0.0) span = 1.0;
    for (int64_t k = 0; k < np; ++k) {
        int b = (int)(((px[k] - lo) / span) * (double)bins);
        if (b < 0) b = 0;
        if (b >= bins) b = bins - 1;
        hp[b] += pw[k];
    }
    for (int64_t k = 0; k < nq; ++k) {
        int b = (int)(((qx[k] - lo) / span) * (double)bins);
        if (b < 0) b = 0;
        if (b >= bins) b = bins - 1;
        hq[b] += qw[k];
    }
    double psi = 0.0;
    for (int b = 0; b < bins; ++b) {
        double p = (hp[b] + 1e-6) / (wp + 1e-6 * (double)bins);
        double q = (hq[b] + 1e-6) / (wq + 1e-6 * (double)bins);
        psi += (p - q) * log(p / q);
    }

    out->ks = ks;
    out->w1 = w1;
    out->psi = psi;
    out->ref_q25 = rq25;
    out->ref_q50 = rq50;
    out->ref_q75 = rq75;
    out->ref_iqr = rq75 - rq25;
    out->cur_q50 = cq50;
    out->cur_iqr = cq75 - cq25;
    return 0;
}
