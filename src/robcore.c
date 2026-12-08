#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include "robcore.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

int rb_solve(size_t n, const double *matrix, const double *rhs, double *solution) {
    if (n == 0 || n > SIZE_MAX / sizeof(double) / n) return 1;
    double *work = malloc(n * n * sizeof(double));
    if (!work) return 1;
    for (size_t i = 0; i < n * n; ++i) {
        if (!isfinite(matrix[i])) {
            free(work);
            return 1;
        }
        work[i] = matrix[i];
    }
    memcpy(solution, rhs, n * sizeof(double));
    for (size_t j = 0; j < n; ++j) {
        size_t pivot = j;
        for (size_t i = j + 1; i < n; ++i) {
            if (fabs(work[i * n + j]) > fabs(work[pivot * n + j])) pivot = i;
        }
        if (work[pivot * n + j] == 0.0) {
            free(work);
            return 1;
        }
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
    free(work);
    return 0;
}

/* 围绕固定参考点 ref（长度为 cols + 1，下标 0 为目标）累积加权二阶矩，
 * 在中心化坐标下求解正规方程，结果对特征与目标的共同平移保持不变。
 * model 非空时，每行权重乘以 Huber 权重 min(1, delta/|residual|)。
 * out 输出截距和 cols 个斜率。 */
static int solve_weighted(const double *data, size_t rows, size_t cols,
                          const double *ref, const double *model, double delta,
                          double *sums, double *cross, double *gram, double *rhs,
                          double *out) {
    size_t n = cols + 1;
    size_t stride = cols + 2;
    memset(sums, 0, n * sizeof(double));
    memset(cross, 0, n * n * sizeof(double));
    double total = 0.0;
    double shift = 0.0;
    if (model) {
        shift = model[0] - ref[0];
        for (size_t j = 0; j < cols; ++j) shift += model[j + 1] * ref[j + 1];
    }
    for (size_t i = 0; i < rows; ++i) {
        const double *row = data + i * stride;
        double weight = row[0];
        if (weight == 0.0) continue;
        if (model) {
            double residual = (row[1] - ref[0]) - shift;
            for (size_t j = 0; j < cols; ++j)
                residual -= model[j + 1] * (row[j + 2] - ref[j + 1]);
            double magnitude = fabs(residual);
            if (magnitude > delta) weight *= delta / magnitude;
        }
        total += weight;
        for (size_t k = 0; k < n; ++k) {
            double wd = weight * (row[k + 1] - ref[k]);
            sums[k] += wd;
            double *crow = cross + k * n;
            for (size_t l = k; l < n; ++l) crow[l] += wd * (row[l + 1] - ref[l]);
        }
    }
    if (!(total > 0.0)) return RB_SINGULAR;
    double inv = 1.0 / total;
    for (size_t j = 0; j < cols; ++j) {
        size_t a = j + 1;
        for (size_t l = 0; l < cols; ++l) {
            size_t b = l + 1;
            double moment = a <= b ? cross[a * n + b] : cross[b * n + a];
            gram[j * cols + l] = moment - sums[a] * sums[b] * inv;
        }
        rhs[j] = cross[a] - sums[0] * sums[a] * inv;
    }
    if (rb_solve(cols, gram, rhs, out + 1)) return RB_SINGULAR;
    double intercept = ref[0] + sums[0] * inv;
    for (size_t j = 0; j < cols; ++j)
        intercept -= out[j + 1] * (ref[j + 1] + sums[j + 1] * inv);
    out[0] = intercept;
    return RB_OK;
}

/* 以原始权重计算加权参考位置，同时校验全部行值有限、权重非负。 */
static int reference(const double *data, size_t rows, size_t cols, double *ref) {
    size_t n = cols + 1;
    size_t stride = cols + 2;
    double total = 0.0;
    for (size_t k = 0; k < n; ++k) ref[k] = 0.0;
    for (size_t i = 0; i < rows; ++i) {
        const double *row = data + i * stride;
        double weight = row[0];
        if (!(weight >= 0.0) || !isfinite(weight)) return RB_BAD_DATA;
        for (size_t k = 1; k < stride; ++k) {
            if (!isfinite(row[k])) return RB_BAD_DATA;
        }
        total += weight;
        for (size_t k = 0; k < n; ++k) ref[k] += weight * row[k + 1];
    }
    if (!(total > 0.0)) return RB_SINGULAR;
    for (size_t k = 0; k < n; ++k) ref[k] /= total;
    return RB_OK;
}

int rb_fit(const double *data, size_t rows, size_t cols,
           double delta, int max_iter,
           double *params, int *iterations, int *converged) {
    if (!data || !params || !iterations || !converged) return RB_BAD_DATA;
    if (rows == 0 || cols == 0 || rows <= cols) return RB_BAD_DATA;
    if (!isfinite(delta) || delta < 0.0 || max_iter < 0) return RB_BAD_DATA;
    size_t n = cols + 1;
    size_t stride = cols + 2;
    if (n > SIZE_MAX / sizeof(double) / n) return RB_BAD_DATA;
    if (rows > SIZE_MAX / sizeof(double) / stride) return RB_BAD_DATA;
    size_t count = 3 * n + n * n + cols * cols + cols;
    if (count > SIZE_MAX / sizeof(double)) return RB_BAD_DATA;
    double *mem = malloc(count * sizeof(double));
    if (!mem) return RB_ALLOC;
    double *ref = mem;
    double *sums = ref + n;
    double *next = sums + n;
    double *cross = next + n;
    double *gram = cross + n * n;
    double *rhs = gram + cols * cols;

    int rc = reference(data, rows, cols, ref);
    if (rc == RB_OK) rc = solve_weighted(data, rows, cols, ref, NULL, 0.0,
                                         sums, cross, gram, rhs, params);
    if (rc == RB_OK) {
        *iterations = 0;
        *converged = 1;
        for (int iter = 1; delta > 0.0 && iter <= max_iter; ++iter) {
            rc = solve_weighted(data, rows, cols, ref, params, delta,
                                sums, cross, gram, rhs, next);
            if (rc) break;
            int settled = 1;
            for (size_t k = 0; k < n; ++k) {
                double diff = fabs(next[k] - params[k]);
                double scale = fmax(1.0, fmax(fabs(next[k]), fabs(params[k])));
                if (diff > 1e-10 * scale) {
                    settled = 0;
                    break;
                }
            }
            memcpy(params, next, n * sizeof(double));
            *iterations = iter;
            *converged = 0;
            if (settled) {
                *converged = 1;
                break;
            }
        }
    }
    free(mem);
    return rc;
}

int rb_scores(const double *data, size_t rows, size_t cols,
              const double *params,
              double *r2, double *rmse, double *residual_mean) {
    if (!data || !params || !r2 || !rmse || !residual_mean) return RB_BAD_DATA;
    if (rows == 0 || cols == 0) return RB_BAD_DATA;
    size_t n = cols + 1;
    size_t stride = cols + 2;
    if (n > SIZE_MAX / sizeof(double) / n) return RB_BAD_DATA;
    double *ref = malloc(n * sizeof(double));
    if (!ref) return RB_ALLOC;
    int rc = reference(data, rows, cols, ref);
    if (rc == RB_OK) {
        double total = 0.0;
        for (size_t i = 0; i < rows; ++i) total += data[i * stride];
        double shift = params[0] - ref[0];
        for (size_t j = 0; j < cols; ++j) shift += params[j + 1] * ref[j + 1];
        double sse = 0.0, tss = 0.0, errors = 0.0;
        for (size_t i = 0; i < rows; ++i) {
            const double *row = data + i * stride;
            double weight = row[0];
            if (weight == 0.0) continue;
            double rel = row[1] - ref[0];
            double residual = rel - shift;
            for (size_t j = 0; j < cols; ++j)
                residual -= params[j + 1] * (row[j + 2] - ref[j + 1]);
            sse += weight * residual * residual;
            tss += weight * rel * rel;
            errors += weight * residual;
        }
        *r2 = tss > 0.0 ? 1.0 - sse / tss : (sse == 0.0 ? 1.0 : 0.0);
        *rmse = sqrt(sse / total);
        *residual_mean = errors / total;
    }
    free(ref);
    return rc;
}
