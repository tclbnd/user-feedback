#include "ineq.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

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

    /* 4. Reject invalid inputs cleanly */
    double bad[3] = {0.0, -1.0, 1.0};
    if (ineq_audit_buffer(bad, 1, 0.5, &res) == 0) {
        fprintf(stderr, "negative value should fail\n");
        return 1;
    }
    if (ineq_audit_file("/nonexistent_ineq_file.bin", 0.5, &res) == 0) {
        fprintf(stderr, "missing file should fail\n");
        return 1;
    }

    printf("native diagnostics passed\n");
    return 0;
}
