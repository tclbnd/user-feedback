#include "pca.h"
#include <math.h>
#include <stdio.h>

int main(void) {
    double rows[20] = {
        1.0, 2.0, 0.5, 1.0,
        2.0, 4.5, 1.0, 2.0,
        3.0, 5.0, 2.5, 1.0,
        4.0, 8.5, 3.0, 2.0,
        5.0, 9.0, 4.5, 1.0,
    };
    pca_result_t res;
    if (pca_audit_buffer(rows, 5, 3, 2, &res) != 0 || !isfinite(res.total_variance)) {
        fprintf(stderr, "basic pca failed\n");
        return 1;
    }

    /* 12-dimensional features (>8) with large baseline offsets */
    double wide[6 * 13];
    for (int i = 0; i < 6; ++i) {
        for (int j = 0; j < 12; ++j) {
            wide[i * 13 + j] = 1e9 * (double)(j + 1) + (double)((i + 1) * (j + 2)) + ((i * j) % 5);
        }
        wide[i * 13 + 12] = 1.0 + (double)(i % 3);
    }
    if (pca_audit_buffer(wide, 6, 12, 4, &res) != 0 || res.eigenvalues[11] < 0.0) {
        fprintf(stderr, "wide pca failed\n");
        return 1;
    }

    double bad[4] = {1.0, 2.0, 3.0, -1.0};
    if (pca_audit_buffer(bad, 1, 3, 1, &res) == 0) {
        fprintf(stderr, "negative weight should fail\n");
        return 1;
    }
    if (pca_audit_file("/nonexistent_pca_file.bin", 1, &res) == 0) {
        fprintf(stderr, "missing file should fail\n");
        return 1;
    }

    printf("native diagnostics passed\n");
    return 0;
}
