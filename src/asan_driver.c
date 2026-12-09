#include "kde.h"
#include <math.h>
#include <stdio.h>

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

    /* Constant input degenerate check */
    double cst[6] = {5.0, 1.0, 5.0, 2.0, 5.0, 3.0};
    if (kde_audit_buffer(cst, 3, 64, 1.0, &res) != 0 || res.has_entropies != 0 || res.bandwidth != 0.0) {
        fprintf(stderr, "constant degenerate check failed\n");
        return 1;
    }

    if (kde_audit_file("/nonexistent_kde_file.bin", 64, 1.0, &res) == 0) {
        fprintf(stderr, "missing file should fail\n");
        return 1;
    }

    printf("native diagnostics passed\n");
    return 0;
}
