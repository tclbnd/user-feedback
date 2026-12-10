#include "../src/covcore.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>

static double lcg_next(uint64_t *st) {
    *st = (*st) * 6364136223846793005ULL + 1442695040888963407ULL;
    return (double)((*st >> 11) & ((1ULL << 53) - 1)) / (double)(1ULL << 53);
}

int main(void) {
    int dims[2] = {6, 28};
    for (int di = 0; di < 2; ++di) {
        int d = dims[di];
        int rows = 400;
        CvAcc *acc = cv_acc_create(d);
        if (!acc) return 1;
        double *row = (double *)malloc((size_t)d * sizeof(double));
        double *mean = (double *)malloc((size_t)d * sizeof(double));
        double *cov = (double *)malloc((size_t)d * (size_t)d * sizeof(double));
        double *q = (double *)malloc((size_t)d * sizeof(double));
        if (!row || !mean || !cov || !q) return 2;

        uint64_t st = 1001ULL + (uint64_t)d;
        for (int r = 0; r < rows; ++r) {
            double base = lcg_next(&st) - 0.5;
            double w = 0.5 + 2.0 * lcg_next(&st);
            for (int c = 0; c < d; ++c) {
                row[c] = 1e6 + 0.3 * base + (lcg_next(&st) - 0.5);
            }
            cv_acc_push(acc, w, row);
        }
        double wsum = 0.0, neff = 0.0, mn = 0.0, mx = 0.0, d2 = 0.0;
        if (cv_acc_finalize(acc, &wsum, &neff, mean, cov) != 0) return 3;
        if (cv_symmetric_eigs(d, cov, &mn, &mx) != 0) return 4;
        for (int c = 0; c < d; ++c) q[c] = mean[c] + 0.25;
        if (cv_mahalanobis_sq(d, mean, cov, 1, q, &d2) != 0) return 5;
        if (!isfinite(mn) || !isfinite(mx) || !isfinite(d2) || mn < -1e-7) {
            fprintf(stderr, "dim=%d invalid mn=%g mx=%g d2=%g\n", d, mn, mx, d2);
            return 6;
        }
        free(row);
        free(mean);
        free(cov);
        free(q);
        cv_acc_destroy(acc);
    }
    printf("asan ok\n");
    return 0;
}
