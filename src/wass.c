#include "wass.h"
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

/* 一组样本：观测值/权重对的紧凑数组，支持就地排序与聚合。 */
typedef struct {
    double x, w;
} Point;

typedef struct {
    Point *p;
    size_t m;      /* 正权观测条数（聚合后为不同支撑点数） */
    double total;  /* 正权之和 */
} Sample;

static int cmp_point(const void *a, const void *b)
{
    double xa = ((const Point *)a)->x;
    double xb = ((const Point *)b)->x;
    return (xa > xb) - (xa < xb);
}

/* 就地按值排序、聚合同值并列，并构建归一化累积质量 c。
 * 不复制输入数组，仅额外申请 8m 的累积质量；c 末位强制为 1 以消除舍入漂移。*/
static int prepare_sample(Sample *s, double **cum_out, size_t *k_out)
{
    size_t m = s->m;
    if (m == 0 || !(s->total > 0.0) || !isfinite(s->total))
        return 1;

    qsort(s->p, m, sizeof(Point), cmp_point);

    double *c = malloc(m * sizeof(*c));
    if (!c)
        return 1;

    /* 排序后同值相邻；聚合结果写回前缀，读取位置始终不先于写入位置。 */
    size_t k = 0;
    double acc = 0.0;
    for (size_t i = 0; i < m;) {
        double value = s->p[i].x;
        double weight = 0.0;
        size_t j = i;
        while (j < m && s->p[j].x == value) {
            weight += s->p[j].w;
            j++;
        }
        s->p[k].x = value;
        s->p[k].w = weight;
        acc += weight / s->total;
        if (!isfinite(acc)) {
            free(c);
            return 1;
        }
        c[k] = acc;
        k++;
        i = j;
    }
    c[k - 1] = 1.0;

    s->m = k;
    *cum_out = c;
    *k_out = k;
    return 0;
}

/*
 * 在合并支撑点上同时核算：
 *   W1 = sum_gap (z_{i+1}-z_i) |F0(z_i)-F1(z_i)|
 *   KS = max_i |F0(z_i)-F1(z_i)|
 * F 在每个支撑点取该点跳跃完成后的右连续值；同值并列一起跳跃。
 */
static int ks_and_w1(const Sample *a, const double *c0,
                     const Sample *b, const double *c1,
                     double *ks, double *w1)
{
    size_t i = 0, j = 0;
    double f0 = 0.0, f1 = 0.0, ks_val = 0.0, w1_val = 0.0;
    double prev = 0.0;
    int have_prev = 0;
    size_t k0 = a->m, k1 = b->m;

    while (i < k0 || j < k1) {
        double z;
        if (j == k1 || (i < k0 && a->p[i].x < b->p[j].x)) {
            z = a->p[i].x;
        } else if (i == k0 || b->p[j].x < a->p[i].x) {
            z = b->p[j].x;
        } else {
            z = a->p[i].x; /* 同值并列：两组在同一点一起跳跃 */
        }

        if (have_prev) {
            double gap = z - prev;
            if (gap < 0.0 || !isfinite(gap))
                return 1;
            w1_val += gap * fabs(f0 - f1);
        }

        int adv0 = (i < k0 && a->p[i].x == z);
        int adv1 = (j < k1 && b->p[j].x == z);
        if (adv0) {
            f0 = c0[i];
            i++;
        }
        if (adv1) {
            f1 = c1[j];
            j++;
        }
        double d = fabs(f0 - f1);
        if (d > ks_val)
            ks_val = d;
        prev = z;
        have_prev = 1;
    }

    if (!isfinite(w1_val) || !isfinite(ks_val))
        return 1;
    *ks = ks_val;
    *w1 = w1_val;
    return 0;
}

/*
 * 完整经验阶梯分位数上的二阶搬土距离：
 *   W2 = sqrt( integral_0^1 |Q0(u)-Q1(u)|^2 du )
 * 分位数仅在各自累积质量点切换，按合并质量断点逐段积分。
 */
static int quantile_w2(const Sample *a, const double *c0,
                       const Sample *b, const double *c1, double *w2)
{
    size_t i = 0, j = 0;
    size_t k0 = a->m, k1 = b->m;
    double lower = 0.0, acc = 0.0;

    while (i < k0 || j < k1) {
        double b0 = (i < k0) ? c0[i] : 1.0;
        double b1 = (j < k1) ? c1[j] : 1.0;
        double upper = (b0 < b1) ? b0 : b1;
        if (upper > 1.0)
            upper = 1.0;

        double du = upper - lower;
        if (du < 0.0 || !isfinite(du))
            return 1;
        if (du > 0.0) {
            double d = a->p[i].x - b->p[j].x;
            acc += du * d * d;
        }

        if (i < k0 && b0 <= upper)
            i++;
        if (j < k1 && b1 <= upper)
            j++;
        lower = upper;
    }

    if (!isfinite(acc) || acc < 0.0)
        return 1;
    *w2 = sqrt(acc);
    if (!isfinite(*w2))
        return 1;
    return 0;
}

static int finish(Sample *s0, Sample *s1, uint64_t n,
                  const uint64_t positive[2], WassResult *result)
{
    double *c0 = NULL, *c1 = NULL;
    size_t k0 = 0, k1 = 0;
    int rc = 1;

    if (prepare_sample(s0, &c0, &k0) || prepare_sample(s1, &c1, &k1))
        goto out;

    double ks, w1, w2;
    if (ks_and_w1(s0, c0, s1, c1, &ks, &w1))
        goto out;
    if (quantile_w2(s0, c0, s1, c1, &w2))
        goto out;

    result->n = n;
    result->positive[0] = positive[0];
    result->positive[1] = positive[1];
    result->w1 = w1;
    result->w2 = w2;
    result->ks = ks;
    result->shift_ratio = (w2 > 0.0) ? w1 / w2 : NAN;
    if (w2 > 0.0 && !isfinite(result->shift_ratio))
        goto out;
    rc = 0;

out:
    free(c0);
    free(c1);
    return rc;
}

int wass_flat(const double *flat, size_t n, size_t shard_rows, WassResult *result)
{
    if (!result || !shard_rows || (n && !flat))
        return 1;
    *result = (WassResult){.n = n};

    Sample s[2] = {{0}, {0}};
    size_t cap[2] = {0, 0};
    double total[2] = {0.0, 0.0};
    uint64_t positive[2] = {0, 0};
    int rc = 1;

    for (size_t base = 0; base < n; base += shard_rows) {
        size_t end = base + shard_rows;
        if (end > n || end < base)
            end = n;
        for (size_t r = base; r < end; r++) {
            double x = flat[3 * r];
            double w = flat[3 * r + 1];
            double g = flat[3 * r + 2];
            if (!isfinite(x) || !isfinite(w) || w < 0.0 ||
                (g != 0.0 && g != 1.0))
                goto out;
            if (w == 0.0)
                continue; /* 零权离群记录不参与统计口径 */
            unsigned k = (g == 1.0);
            if (positive[k] == cap[k]) {
                size_t ncap = cap[k] ? cap[k] * 2 : 16;
                Point *np = realloc(s[k].p, ncap * sizeof(*np));
                if (!np)
                    goto out;
                s[k].p = np;
                cap[k] = ncap;
            }
            s[k].p[positive[k]].x = x;
            s[k].p[positive[k]].w = w;
            total[k] += w;
            positive[k]++;
        }
    }

    if (!positive[0] || !positive[1])
        goto out;
    s[0].m = positive[0];
    s[1].m = positive[1];
    s[0].total = total[0];
    s[1].total = total[1];
    rc = finish(&s[0], &s[1], n, positive, result);

out:
    free(s[0].p);
    free(s[1].p);
    return rc;
}

/* 从某行解析样本编号，非法返回 -1。row 指向该行起始。 */
static int row_group(const unsigned char *row, int layout)
{
    if (layout == 0) {
        int64_t g;
        memcpy(&g, row + 16, sizeof(g));
        if (g != 0 && g != 1)
            return -1;
        return (int)g;
    }
    double g;
    memcpy(&g, row + 16, sizeof(g));
    if (g != 0.0 && g != 1.0)
        return -1;
    return g == 1.0;
}

int wass_packed(const void *data, size_t n, int layout, WassResult *result)
{
    if (!result || (n && !data) || (layout != 0 && layout != 1))
        return 1;
    *result = (WassResult){.n = n};

    const unsigned char *base = (const unsigned char *)data;

    /* 第一遍：校验并统计各组正权条数，确定精确分配大小。 */
    uint64_t positive[2] = {0, 0};
    double total[2] = {0.0, 0.0};
    for (size_t r = 0; r < n; r++) {
        const unsigned char *row = base + 24 * r;
        double x, w;
        memcpy(&x, row, sizeof(x));
        memcpy(&w, row + 8, sizeof(w));
        if (!isfinite(x) || !isfinite(w) || w < 0.0)
            return 1;
        int g = row_group(row, layout);
        if (g < 0)
            return 1;
        if (w != 0.0) {
            positive[g]++;
            total[g] += w;
        }
    }
    if (!positive[0] || !positive[1])
        return 1;

    /* 精确分配两组 Point 数组，合计恰为正权观测数（<= n）。 */
    Sample s[2] = {{0}, {0}};
    for (int g = 0; g < 2; g++) {
        s[g].p = malloc(positive[g] * sizeof(Point));
        s[g].m = positive[g];
        s[g].total = total[g];
        if (!s[g].p) {
            free(s[0].p);
            free(s[1].p);
            return 1;
        }
    }

    /* 第二遍：直接写入各组数组 */
    size_t fill[2] = {0, 0};
    for (size_t r = 0; r < n; r++) {
        const unsigned char *row = base + 24 * r;
        double w;
        memcpy(&w, row + 8, sizeof(w));
        if (w == 0.0)
            continue;
        int g = row_group(row, layout);
        double x;
        memcpy(&x, row, sizeof(x));
        s[g].p[fill[g]].x = x;
        s[g].p[fill[g]].w = w;
        fill[g]++;
    }

    int rc = finish(&s[0], &s[1], n, positive, result);
    free(s[0].p);
    free(s[1].p);
    return rc;
}
