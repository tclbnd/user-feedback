#include "kde.h"
#include <math.h>
#include <stdio.h>

static int expect_fail(int rc, const char *name) {
    if (rc == 0) {
        fprintf(stderr, "%s: expected rejection, got success\n", name);
        return 1;
    }
    return 0;
}

int main(void) {
    double rows[16] = {
        -2.0, 1.0,
        -1.0, 2.0,
        0.0, 3.0,
        1.0, 2.0,
        2.0, 1.0,
        3.0, 1.0,
        4.0, 0.5,
        -3.0, 0.5,
    };
    kde_result_t res;
    if (kde_audit_buffer(rows, 8, 32, 1.0, &res) != 0 || !isfinite(res.bandwidth)) {
        fprintf(stderr, "basic kde failed\n");
        return 1;
    }

    /* High grid size (>64 up to 256) with large baseline offset */
    double shifted[16];
    for (int i = 0; i < 8; ++i) {
        shifted[2 * i] = rows[2 * i] + 1e9;
        shifted[2 * i + 1] = rows[2 * i + 1];
    }
    if (kde_audit_buffer(shifted, 8, 128, 1.0, &res) != 0 || res.bandwidth <= 0.0) {
        fprintf(stderr, "wide grid kde failed\n");
        return 1;
    }
    /* Maximum grid size must not overflow the (formerly 64-entry) density array. */
    if (kde_audit_buffer(shifted, 8, 256, 1.0, &res) != 0 || !isfinite(res.grid_mass)) {
        fprintf(stderr, "max grid kde failed\n");
        return 1;
    }

    /* Constant input degenerate check */
    double cst[6] = {5.0, 1.0, 5.0, 2.0, 5.0, 3.0};
    if (kde_audit_buffer(cst, 3, 64, 1.0, &res) != 0 || res.has_entropies != 0 || res.bandwidth != 0.0) {
        fprintf(stderr, "constant degenerate check failed\n");
        return 1;
    }

    /* Single positive-weight record is degenerate as well. */
    double one[4] = {42.0, 1.0, 43.0, 0.0};
    if (kde_audit_buffer(one, 2, 64, 1.0, &res) != 0 || res.has_entropies != 0 ||
        res.bandwidth != 0.0 || res.positive != 1) {
        fprintf(stderr, "single positive record check failed\n");
        return 1;
    }

    /* All-zero weights, negative weight, non-finite value, bad parameters. */
    double zeros[4] = {1.0, 0.0, 2.0, 0.0};
    if (expect_fail(kde_audit_buffer(zeros, 2, 64, 1.0, &res), "zero weights")) return 1;

    double neg[4] = {1.0, 1.0, 2.0, -0.5};
    if (expect_fail(kde_audit_buffer(neg, 2, 64, 1.0, &res), "negative weight")) return 1;

    double bad[4] = {INFINITY, 1.0, 2.0, 1.0};
    if (expect_fail(kde_audit_buffer(bad, 2, 64, 1.0, &res), "infinite value")) return 1;

    double nanw[4] = {1.0, 1.0, 2.0, NAN};
    if (expect_fail(kde_audit_buffer(nanw, 2, 64, 1.0, &res), "nan weight")) return 1;

    if (expect_fail(kde_audit_buffer(rows, 8, 7, 1.0, &res), "grid too small")) return 1;
    if (expect_fail(kde_audit_buffer(rows, 8, 257, 1.0, &res), "grid too large")) return 1;
    if (expect_fail(kde_audit_buffer(rows, 8, 64, 0.0, &res), "bw zero")) return 1;
    if (expect_fail(kde_audit_buffer(rows, 8, 64, 11.0, &res), "bw too large")) return 1;
    if (expect_fail(kde_audit_buffer(NULL, 8, 64, 1.0, &res), "null rows")) return 1;
    if (expect_fail(kde_audit_buffer(rows, 0, 64, 1.0, &res), "empty n")) return 1;

    if (kde_audit_file("/nonexistent_kde_file.bin", 64, 1.0, &res) == 0) {
        fprintf(stderr, "missing file should fail\n");
        return 1;
    }

    printf("native diagnostics passed\n");
    return 0;
}
