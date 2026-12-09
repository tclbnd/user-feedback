#include "ineq.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int approx(double a, double b, double tol) {
    return fabs(a - b) <= tol * (1.0 + fabs(a) + fabs(b));
}

int main(void) {
    /* 1. Basic multi-group buffer check */
    double rows[18] = {
        0.0, 10.0, 1.0,
        0.0, 20.0, 2.0,
        1.0, 30.0, 1.0,
        1.0, 60.0, 3.0,
        2.0, 40.0, 1.0,
        2.0, 80.0, 2.0,
    };
    ineq_result_t res;
    if (ineq_audit_buffer(rows, 6, 0.5, &res) != 0) {
        fprintf(stderr, "basic audit failed\n");
        return 1;
    }
    if (!isfinite(res.gini) || res.positive != 6) {
        fprintf(stderr, "unexpected basic result\n");
        return 1;
    }
    /* decomposition must be exactly additive */
    if (!approx(res.theil_t, res.theil_t_between + res.theil_t_within, 1e-12)) {
        fprintf(stderr, "theil T decomposition mismatch\n");
        return 1;
    }
    if (!approx(res.theil_l, res.theil_l_between + res.theil_l_within, 1e-12)) {
        fprintf(stderr, "theil L decomposition mismatch\n");
        return 1;
    }

    /* 2. High group index (>32 and up to 4095) check */
    double wide[12] = {
        0.0, 15.0, 1.0,
        35.0, 25.0, 2.0,
        512.0, 50.0, 1.0,
        4095.0, 90.0, 2.0,
    };
    if (ineq_audit_buffer(wide, 4, 0.5, &res) != 0) {
        fprintf(stderr, "wide group audit failed\n");
        return 1;
    }
    if (res.active_groups != 4) {
        fprintf(stderr, "unexpected active_groups=%llu\n", (unsigned long long)res.active_groups);
        return 1;
    }

    /* 3. Zero-value edge with epsilon > 1 */
    double zrows[9] = {
        0.0, 0.0, 1.0,
        0.0, 10.0, 2.0,
        1.0, 40.0, 1.0,
    };
    if (ineq_audit_buffer(zrows, 3, 2.0, &res) != 0) {
        fprintf(stderr, "zero value audit failed\n");
        return 1;
    }
    if (res.has_theil_l != 0 || fabs(res.atkinson - 1.0) > 1e-12) {
        fprintf(stderr, "unexpected zero-value edge\n");
        return 1;
    }
    /* with epsilon < 1 the same data yields a finite Atkinson below 1 */
    if (ineq_audit_buffer(zrows, 3, 0.5, &res) != 0 ||
        !isfinite(res.atkinson) || res.atkinson >= 1.0 || res.has_theil_l != 0) {
        fprintf(stderr, "zero-value epsilon<1 edge failed\n");
        return 1;
    }

    /* 4. Reject invalid inputs cleanly */
    double bad[3] = {0.0, -1.0, 1.0};
    if (ineq_audit_buffer(bad, 1, 0.5, &res) == 0) {
        fprintf(stderr, "negative value should fail\n");
        return 1;
    }
    double badw[3] = {0.0, 10.0, -1.0};
    if (ineq_audit_buffer(badw, 1, 0.5, &res) == 0) {
        fprintf(stderr, "negative weight should fail\n");
        return 1;
    }
    double badg[3] = {4096.0, 10.0, 1.0};
    if (ineq_audit_buffer(badg, 1, 0.5, &res) == 0) {
        fprintf(stderr, "group id 4096 should fail\n");
        return 1;
    }
    double nanrow[3] = {0.0, NAN, 1.0};
    if (ineq_audit_buffer(nanrow, 1, 0.5, &res) == 0) {
        fprintf(stderr, "NaN value should fail\n");
        return 1;
    }
    if (ineq_audit_file("/nonexistent_ineq_file.bin", 0.5, &res) == 0) {
        fprintf(stderr, "missing file should fail\n");
        return 1;
    }

    /* 5. Scale invariance: values and weights multiplied by extreme factors */
    size_t n = 2000;
    double *base = (double *)malloc(n * 3 * sizeof(double));
    double *scaled = (double *)malloc(n * 3 * sizeof(double));
    if (!base || !scaled) {
        fprintf(stderr, "alloc failed\n");
        return 1;
    }
    unsigned seed = 12345u;
    for (size_t i = 0; i < n; ++i) {
        seed = seed * 1103515245u + 12345u;
        double y = 1.0 + (double)(seed % 10000) / 7.0;
        seed = seed * 1103515245u + 12345u;
        double w = 0.5 + (double)(seed % 50) / 9.0;
        base[3 * i] = (double)(i % 8);
        base[3 * i + 1] = y;
        base[3 * i + 2] = w;
        scaled[3 * i] = (double)(7 - (int)(i % 8));          /* renumbered */
        scaled[3 * i + 1] = y * 1e250;                        /* huge scale */
        scaled[3 * i + 2] = w * 1e-200;                       /* tiny scale */
    }
    ineq_result_t r1, r2;
    if (ineq_audit_buffer(base, n, 0.7, &r1) != 0 ||
        ineq_audit_buffer(scaled, n, 0.7, &r2) != 0) {
        fprintf(stderr, "scale invariance setup failed\n");
        return 1;
    }
    const double tol = 1e-10;
    if (!approx(r1.gini, r2.gini, tol) ||
        !approx(r1.theil_t, r2.theil_t, tol) ||
        !approx(r1.theil_l, r2.theil_l, tol) ||
        !approx(r1.atkinson, r2.atkinson, tol) ||
        !isfinite(r2.gini) || !isfinite(r2.theil_t) || !isfinite(r2.atkinson)) {
        fprintf(stderr, "scale invariance failed: g %.17g %.17g\n", r1.gini, r2.gini);
        return 1;
    }
    for (int d = 0; d < 10; ++d) {
        if (!approx(r1.lorenz[d], r2.lorenz[d], tol)) {
            fprintf(stderr, "lorenz invariance failed at %d\n", d);
            return 1;
        }
    }

    /* 6. Population replication (each record duplicated 5x) is invariant */
    size_t m = 400;
    double *rep = (double *)malloc(m * 5 * 3 * sizeof(double));
    if (!rep) {
        fprintf(stderr, "alloc failed\n");
        return 1;
    }
    for (int k = 0; k < 5; ++k) {
        memcpy(rep + (size_t)k * m * 3, base, m * 3 * sizeof(double));
    }
    ineq_result_t r3, r4;
    if (ineq_audit_buffer(base, m, 0.5, &r3) != 0 ||
        ineq_audit_buffer(rep, m * 5, 0.5, &r4) != 0) {
        fprintf(stderr, "replication setup failed\n");
        return 1;
    }
    if (!approx(r3.gini, r4.gini, tol) || !approx(r3.theil_t, r4.theil_t, tol)) {
        fprintf(stderr, "replication invariance failed\n");
        return 1;
    }

    /* 7. Zero-weight rows are fully ignored for counts and results */
    double zw[12] = {
        3.0, 0.0, 0.0,        /* stopped meter in an otherwise unused group */
        0.0, 10.0, 1.0,
        0.0, 20.0, 1.0,
        1.0, 30.0, 1.0,
    };
    if (ineq_audit_buffer(zw, 4, 0.5, &res) != 0) {
        fprintf(stderr, "zero-weight audit failed\n");
        return 1;
    }
    if (res.active_groups != 2 || res.positive != 3) {
        fprintf(stderr, "zero-weight counting failed: %llu %llu\n",
                (unsigned long long)res.active_groups,
                (unsigned long long)res.positive);
        return 1;
    }

    free(base);
    free(scaled);
    free(rep);
    printf("native diagnostics passed\n");
    return 0;
}
