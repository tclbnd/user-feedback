#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include "robcore.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

int rb_solve(size_t n, const double *matrix, const double *rhs, double *solution) {
    double work[17 * 17];
    double *entries = work;
    for (size_t i = 0; i < n * n; ++i) {
        if (!isfinite(matrix[i])) return 1;
        entries[i] = matrix[i];
    }
    memcpy(solution, rhs, n * sizeof(double));
    for (size_t j = 0; j < n; ++j) {
        size_t pivot = j;
        for (size_t i = j + 1; i < n; ++i) {
            if (fabs(work[i * n + j]) > fabs(work[pivot * n + j])) pivot = i;
        }
        if (work[pivot * n + j] == 0.0) return 1;
        if (pivot != j) {
            for (size_t k = j; k < n; ++k) {
                double value = work[j * n + k];
                work[j * n + k] = work[pivot * n + k];
                work[pivot * n + k] = value;
            }
            double value = solution[j];
            solution[j] = solution[pivot];
            solution[pivot] = value;
        }
        for (size_t i = j + 1; i < n; ++i) {
            double step = work[i * n + j] / work[j * n + j];
            for (size_t k = j + 1; k < n; ++k) work[i * n + k] -= step * work[j * n + k];
            solution[i] -= step * solution[j];
        }
    }
    for (size_t i = n; i-- > 0;) {
        for (size_t j = i + 1; j < n; ++j) solution[i] -= work[i * n + j] * solution[j];
        solution[i] /= work[i * n + i];
    }
    return 0;
}

typedef struct {
    size_t n;
    double *gram;
    double *rhs;
} Accumulator;

void rb_acc_free(Accumulator *acc) {
    if (!acc) return;
    free(acc->gram);
    free(acc->rhs);
    free(acc);
}

Accumulator *rb_acc_new(size_t cols) {
    size_t n = cols + 1;
    if (n == 0 || n > SIZE_MAX / sizeof(double) / n) return NULL;
    Accumulator *acc = calloc(1, sizeof(*acc));
    if (!acc) return NULL;
    acc->n = n;
    acc->gram = calloc(n * n, sizeof(double));
    acc->rhs = calloc(n, sizeof(double));
    if (!acc->gram || !acc->rhs) {
        rb_acc_free(acc);
        return NULL;
    }
    return acc;
}

int rb_acc_add(Accumulator *acc, const double *row) {
    size_t n = acc->n;
    double weight = row[0];
    if (!(weight >= 0.0) || !isfinite(weight)) return 1;
    for (size_t i = 1; i <= n; ++i) {
        if (!isfinite(row[i])) return 1;
    }
    for (size_t i = 0; i < n; ++i) {
        double weighted = weight * (i == 0 ? 1.0 : row[i + 1]);
        acc->rhs[i] += weighted * row[1];
        acc->gram[i * n] += weighted;
        for (size_t j = 1; j < n; ++j) acc->gram[i * n + j] += weighted * row[j + 1];
    }
    return 0;
}

int rb_acc_fit(Accumulator *acc, double *params, double *weight) {
    size_t n = acc->n;
    *weight = acc->gram[0];
    if (!(*weight > 0.0)) return 1;
    for (size_t i = 1; i < n; ++i) acc->gram[i * n + i] += 1e-6;
    return rb_solve(n, acc->gram, acc->rhs, params);
}
