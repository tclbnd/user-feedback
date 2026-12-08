#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include "../src/robcore.h"

#include <math.h>
#include <stdio.h>

int main(void) {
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
    puts("robcore_asan OK (28 features)");
    return 0;
}
