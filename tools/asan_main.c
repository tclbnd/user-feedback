#include "../src/driftcore.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>

int main(void) {
    int n = 500;
    double *pw = (double *)malloc((size_t)n * sizeof(double));
    double *px = (double *)malloc((size_t)n * sizeof(double));
    double *qw = (double *)malloc((size_t)n * sizeof(double));
    double *qx = (double *)malloc((size_t)n * sizeof(double));
    if (!pw || !px || !qw || !qx) return 1;
    for (int i = 0; i < n; ++i) {
        pw[i] = 1.0 + (double)(i % 5) * 0.5;
        px[i] = (double)i * 0.01;
        qw[i] = 1.0 + (double)((i + 2) % 5) * 0.5;
        qx[i] = (double)i * 0.01 + 0.05;
    }
    int bin_list[2] = {10, 64};
    for (int bi = 0; bi < 2; ++bi) {
        DriftMetrics m;
        if (dc_compare_arrays(n, pw, px, n, qw, qx, bin_list[bi], &m) != 0) return 2;
        if (!isfinite(m.ks) || !isfinite(m.w1) || !isfinite(m.psi) || m.psi < -1e-12) return 3;
    }
    free(pw);
    free(px);
    free(qw);
    free(qx);
    printf("asan ok\n");
    return 0;
}
