#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include "../src/robcore.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>

static int check_solve(void) {
    enum { cols = 28, n = cols + 1 };
    double matrix[n * n], rhs[n], solution[n];
    /* A full-rank system with a known solution and an intercept coordinate. */
    for (size_t i = 0; i < n; ++i) {
        rhs[i] = 0.0;
        for (size_t j = 0; j < n; ++j) {
            double a = i == j ? 2.0 + (double)i / n : 0.125;
            matrix[i * n + j] = a;
            rhs[i] += a * (double)(j + 1);
        }
    }
    if (rb_solve(n, matrix, rhs, solution) != 0) {
        fputs("diagnostic solve failed\n", stderr);
        return 1;
    }
    for (size_t i = 0; i < n; ++i) {
        if (!isfinite(solution[i]) || fabs(solution[i] - (double)(i + 1)) > 1e-9) {
            fputs("diagnostic coefficient mismatch\n", stderr);
            return 1;
        }
    }
    return 0;
}

static double slope(size_t j) {
    return 0.5 * (double)(j % 7) - 1.5;
}

static int check_fit(void) {
    enum { rows = 96, cols = 28, stride = cols + 2 };
    double *data = malloc((size_t)rows * stride * sizeof(double));
    double params[cols + 1], r2, rmse, residual_mean;
    int iterations = -1, converged = -1, rc = 0;
    if (!data) return 1;
    /* Exact linear data with varied weights, including one zero-weight row. */
    for (size_t i = 0; i < rows; ++i) {
        double *row = data + i * stride;
        double y = 2.0;
        row[0] = i == 3 ? 0.0 : 0.5 + 0.25 * (double)(i % 5);
        for (size_t j = 0; j < cols; ++j) {
            double x = fmod(0.613 * (double)(i + 1) * (double)(j + 1)
                            + 0.177 * (double)(j * j + i), 4.0) - 2.0;
            row[j + 2] = x;
            y += slope(j) * x;
        }
        row[1] = y;
    }
    if (rb_fit(data, rows, cols, 0.0, 0, params, &iterations, &converged) != RB_OK) {
        fputs("diagnostic fit failed\n", stderr);
        rc = 1;
    }
    if (!rc && (fabs(params[0] - 2.0) > 1e-9 || iterations != 0)) rc = 1;
    for (size_t j = 0; j < cols && !rc; ++j) {
        if (!isfinite(params[j + 1]) || fabs(params[j + 1] - slope(j)) > 1e-9) {
            fputs("diagnostic fit coefficient mismatch\n", stderr);
            rc = 1;
        }
    }
    if (!rc && rb_fit(data, rows, cols, 0.5, 25, params, &iterations, &converged) == RB_OK) {
        if (!converged || iterations < 1 || fabs(params[0] - 2.0) > 1e-9) {
            fputs("diagnostic huber mismatch\n", stderr);
            rc = 1;
        }
    } else if (!rc) {
        fputs("diagnostic huber failed\n", stderr);
        rc = 1;
    }
    if (!rc && rb_scores(data, rows, cols, params, &r2, &rmse, &residual_mean) == RB_OK) {
        if (fabs(r2 - 1.0) > 1e-9 || rmse > 1e-9 || fabs(residual_mean) > 1e-9) {
            fputs("diagnostic scores mismatch\n", stderr);
            rc = 1;
        }
    } else if (!rc) {
        fputs("diagnostic scores failed\n", stderr);
        rc = 1;
    }
    free(data);
    return rc;
}

int main(void) {
    if (check_solve()) return 1;
    if (check_fit()) return 1;
    puts("robcore_asan OK (28 features)");
    return 0;
}
