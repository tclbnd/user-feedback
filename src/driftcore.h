#ifndef DRIFTCORE_H
#define DRIFTCORE_H

#include <stdint.h>

typedef struct {
    double ks;
    double w1;
    double psi;
    double ref_q25;
    double ref_q50;
    double ref_q75;
    double ref_iqr;
    double cur_q50;
    double cur_iqr;
} DriftMetrics;

int dc_compare_arrays(int64_t np, const double *pw, const double *px,
                      int64_t nq, const double *qw, const double *qx,
                      int bins, DriftMetrics *out);

#endif
