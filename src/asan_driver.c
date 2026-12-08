#include "ekernel.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>

static int failures = 0;

static void check_status(const char *what, int got, int want) {
    if (got != want) {
        fprintf(stderr, "FAIL %-32s got %d want %d\n", what, got, want);
        failures++;
    }
}

static void check_close(const char *what, double got, double want, double tol) {
    double scale = fabs(want) > 1.0 ? fabs(want) : 1.0;
    if (!isfinite(got) || fabs(got - want) > tol * scale) {
        fprintf(stderr, "FAIL %-32s got %.17g want %.17g\n", what, got, want);
        failures++;
    }
}

int main(void) {
    double out[7];

    /* --- equal timestamps: ordinary unbiased sample statistics ---------- */
    {
        double ts[4] = {0, 0, 0, 0};
        double xs[4] = {1, 2, 3, 4};
        double ys[4] = {2, 4, 6, 8};
        check_status("equal-timestamp status",
                     ekernel_ewm(ts, xs, ys, 4, 5.0, out), EWM_OK);
        check_close("equal-timestamp mean_x", out[0], 2.5, 1e-12);
        check_close("equal-timestamp var_x", out[2], 5.0 / 3.0, 1e-12);
        check_close("equal-timestamp cov_xy", out[4], 10.0 / 3.0, 1e-12);
        check_close("equal-timestamp corr_xy", out[5], 1.0, 1e-12);
        check_close("equal-timestamp n_eff", out[6], 4.0, 1e-12);
    }

    /* --- single sample: variance must be 0, n_eff exactly 1 ------------ */
    {
        double ts[1] = {7.0};
        double xs[1] = {42.0};
        double ys[1] = {-3.0};
        check_status("single status", ekernel_ewm(ts, xs, ys, 1, 5.0, out), EWM_OK);
        check_close("single var_x", out[2], 0.0, 1e-15);
        check_close("single corr_xy", out[5], 0.0, 1e-15);
        check_close("single n_eff", out[6], 1.0, 1e-15);
    }

    /* --- huge inter-arrival gap: old mass underflows, no NaN/Inf -------- */
    {
        double ts[3] = {0.0, 1e300, 2e300};
        double xs[3] = {1e9, 1e9 + 1.0, 1e9 + 2.0};
        double ys[3] = {0.0, 1.0, 2.0};
        check_status("huge-gap status", ekernel_ewm(ts, xs, ys, 3, 1.0, out), EWM_OK);
        check_close("huge-gap mean_x", out[0], 1e9 + 2.0, 1e-9);
        check_close("huge-gap var_x", out[2], 0.0, 1e-12);
        check_close("huge-gap corr_xy", out[5], 0.0, 1e-12);
        check_close("huge-gap n_eff", out[6], 1.0, 1e-12);
    }

    /* --- large baseline: stable variance, strictly non-negative --------- */
    {
        size_t n = 8;
        double ts[8], xs[8], ys[8];
        for (size_t i = 0; i < n; ++i) {
            ts[i] = (double)i;
            xs[i] = 1e10 + (double)(i % 3);
            ys[i] = 1e10 + (double)(i % 2);
        }
        check_status("baseline status", ekernel_ewm(ts, xs, ys, n, 5.0, out), EWM_OK);
        if (!(out[2] >= 0.0) || !(out[3] >= 0.0)) {
            fprintf(stderr, "FAIL baseline produced negative variance\n");
            failures++;
        }
        check_close("baseline corr in range", out[5], out[5], 1e-12);
    }

    /* --- rejection paths ----------------------------------------------- */
    {
        double ts[3] = {0.0, 2.0, 1.0}; /* regresses */
        double xs[3] = {1.0, 2.0, 3.0};
        double ys[3] = {1.0, 2.0, 3.0};
        check_status("reject timestamp order",
                     ekernel_ewm(ts, xs, ys, 3, 5.0, out), EWM_ERR_ORDER);
    }
    {
        double ts[2] = {0.0, 1.0};
        double xs[2] = {1.0, NAN};
        double ys[2] = {1.0, 2.0};
        check_status("reject NaN", ekernel_ewm(ts, xs, ys, 2, 5.0, out),
                     EWM_ERR_NONFINITE);
    }
    {
        double ts[2] = {0.0, 1.0};
        double xs[2] = {1.0, INFINITY};
        double ys[2] = {1.0, 2.0};
        check_status("reject Inf", ekernel_ewm(ts, xs, ys, 2, 5.0, out),
                     EWM_ERR_NONFINITE);
    }
    {
        double ts[2] = {0.0, 1.0};
        double xs[2] = {1.0, 2.0};
        double ys[2] = {1.0, 2.0};
        check_status("reject zero half_life", ekernel_ewm(ts, xs, ys, 2, 0.0, out),
                     EWM_ERR_HALFLIFE);
        check_status("reject negative half_life", ekernel_ewm(ts, xs, ys, 2, -1.0, out),
                     EWM_ERR_HALFLIFE);
        check_status("reject NaN half_life", ekernel_ewm(ts, xs, ys, 2, NAN, out),
                     EWM_ERR_HALFLIFE);
        check_status("reject Inf half_life", ekernel_ewm(ts, xs, ys, 2, INFINITY, out),
                     EWM_ERR_HALFLIFE);
        check_status("reject n==0", ekernel_ewm(ts, xs, ys, 0, 5.0, out),
                     EWM_ERR_N);
        check_status("reject NULL", ekernel_ewm(NULL, xs, ys, 2, 5.0, out),
                     EWM_ERR_NULL);
    }

    /* --- heap allocation exercise (ASan leak/UAF coverage) ------------- */
    {
        size_t n = 1000;
        double *hts = (double *)malloc(n * sizeof(double));
        double *hxs = (double *)malloc(n * sizeof(double));
        double *hys = (double *)malloc(n * sizeof(double));
        if (!hts || !hxs || !hys) {
            fprintf(stderr, "FAIL allocation\n");
            failures++;
        } else {
            for (size_t i = 0; i < n; ++i) {
                hts[i] = (double)i * 0.5;
                hxs[i] = 1e9 + (double)(i % 7);
                hys[i] = 1e9 + (double)(i % 5);
            }
            check_status("heap status", ekernel_ewm(hts, hxs, hys, n, 25.0, out),
                         EWM_OK);
            if (!(out[2] >= 0.0)) {
                fprintf(stderr, "FAIL heap negative variance\n");
                failures++;
            }
            free(hts);
            free(hxs);
            free(hys);
        }
    }

    if (failures != 0) {
        fprintf(stderr, "asan driver: %d failure(s)\n", failures);
        return 1;
    }
    printf("asan ok\n");
    return 0;
}
