#include "anova.h"
#include <math.h>
#include <stdio.h>

int main(void) {
    double rows[24] = {
        0.0, 10.0, 1.0,
        0.0, 12.0, 2.0,
        0.0, 14.0, 1.0,
        1.0, 20.0, 1.0,
        1.0, 25.0, 2.0,
        1.0, 30.0, 1.0,
        2.0, 40.0, 2.0,
        2.0, 44.0, 2.0,
    };
    anova_result_t res;
    if (anova_audit_buffer(rows, 8, &res) != 0 || res.active_groups != 3 || !isfinite(res.eta_sq)) {
        fprintf(stderr, "basic check failed\n");
        return 1;
    }

    /* High group ids (>16 up to 4095) with large baseline offset */
    double wide[18] = {
        20.0, 1e9 + 1.0, 1.0,
        20.0, 1e9 + 3.0, 2.0,
        20.0, 1e9 + 5.0, 1.0,
        4095.0, 1e9 + 11.0, 1.0,
        4095.0, 1e9 + 15.0, 2.0,
        4095.0, 1e9 + 19.0, 1.0,
    };
    if (anova_audit_buffer(wide, 6, &res) != 0 || res.active_groups != 2 || res.var_within <= 0.0) {
        fprintf(stderr, "wide/offset check failed\n");
        return 1;
    }

    /* Reject single active group and missing file */
    double one[6] = {0.0, 1.0, 1.0, 0.0, 2.0, 1.0};
    if (anova_audit_buffer(one, 2, &res) == 0) {
        fprintf(stderr, "single group should fail\n");
        return 1;
    }
    if (anova_audit_file("/nonexistent_anova_file.bin", &res) == 0) {
        fprintf(stderr, "missing file should fail\n");
        return 1;
    }

    printf("native diagnostics passed\n");
    return 0;
}
