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

/* Interleaved record streams: precs[2*i] = weight, precs[2*i+1] = value
 * (little-endian DFSM0001 record layout, native double order).
 * The buffers are writable and are sorted in place by ascending value so
 * repeated discrete values are coalesced during the sweep.  This entry point
 * lets the Python loader hand the file buffer straight to the core without
 * materializing per-record Python floats.  Returns 0 on success, negative on
 * invalid arguments / non-positive weights / non-finite input / allocation
 * failure. */
int dc_compare_records(int64_t np, double *precs,
                       int64_t nq, double *qrecs,
                       int bins, DriftMetrics *out);

#endif
