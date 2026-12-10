#ifndef LOCREG_H
#define LOCREG_H
#include <stddef.h>
#include <stdint.h>

#define LOCREG_MAX_GRID 256
typedef struct {
    uint64_t n, positive;
    double bandwidth, edf_nw, edf_ll, rdf_nw, rdf_ll;
    double residual_nw, residual_ll, r2_nw, r2_ll, adjusted_nw, adjusted_ll;
    double loo_residual, loo_r2;
    double grid[LOCREG_MAX_GRID][3];
} locreg_result;

int locreg_audit(const double *rows, size_t n, double bandwidth, size_t grid,
                 size_t shard, locreg_result *out);
#endif
