#ifndef ROBCORE_H
#define ROBCORE_H

#include <stddef.h>
#include <stdint.h>

enum {
    RB_OK = 0,
    RB_BAD_DATA = 1,
    RB_SINGULAR = 2,
    RB_ALLOC = 3
};

int rb_solve(size_t n, const double *matrix, const double *rhs, double *solution);

/* 带截距的加权最小二乘；delta > 0 时从最小二乘起步做 Huber 迭代，
 * 每轮权重为原始权重乘以 min(1, delta/|residual|)，相对收敛容差 1e-10。
 * data 按行排列，每行 cols + 2 个双精度：权重、目标、特征。
 * params 输出截距和 cols 个斜率。 */
int rb_fit(const double *data, size_t rows, size_t cols,
           double delta, int max_iter,
           double *params, int *iterations, int *converged);

/* 以文件中的原始权重计算 r2、加权均方根误差和加权平均残差。 */
int rb_scores(const double *data, size_t rows, size_t cols,
              const double *params,
              double *r2, double *rmse, double *residual_mean);

#endif
