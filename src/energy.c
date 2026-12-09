#include "energy.h"

#include <errno.h>
#include <float.h>
#include <math.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

#define ENERGY_READ_CHUNK_ROWS 4096U

enum EnergyCode {
    E_OK = 0,
    E_ARG = 1,
    E_IO = 2,
    E_HEADER = 3,
    E_BAD_INPUT = 4,
    E_DOMAIN = 5,
    E_OVERFLOW = 6,
    E_NOMEM = 7
};

static char g_error[512];

const char *energy_last_error(void)
{
    return g_error;
}

static int set_error(int code, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(g_error, sizeof(g_error), fmt, ap);
    va_end(ap);
    return code;
}

static void clear_error(void)
{
    g_error[0] = '\0';
}

typedef struct {
    double value;
    double weight;
    uint32_t group;
    uint32_t id;
} GNode;

typedef struct {
    double x;
    double y;
    double w;
} PNode;

static int cmp_group(const void *a, const void *b)
{
    const GNode *ga = (const GNode *)a;
    const GNode *gb = (const GNode *)b;

    if (ga->value < gb->value)
        return -1;
    if (ga->value > gb->value)
        return 1;
    if (ga->group < gb->group)
        return -1;
    if (ga->group > gb->group)
        return 1;
    if (ga->id < gb->id)
        return -1;
    if (ga->id > gb->id)
        return 1;
    return 0;
}

static void init_result(EnergyResult *out, size_t n, size_t mode)
{
    out->n = n;
    out->positive = 0;
    out->mode = mode;
    out->metric[0] = NAN;
    out->metric[1] = NAN;
    out->metric[2] = NAN;
}

static uint64_t le_read64(const unsigned char *p)
{
    uint64_t value = 0;
    for (int i = 0; i < 8; ++i)
        value |= (uint64_t)p[i] << (8 * i);
    return value;
}

static int check_triple(double a, double b, double c, size_t mode, size_t index)
{
    if (!isfinite(a) || !isfinite(b) || !isfinite(c)) {
        return set_error(E_BAD_INPUT,
                         "record %zu contains a non-finite reading", index + 1);
    }

    if (mode == 0) {
        if (b < 0.0) {
            return set_error(E_BAD_INPUT,
                             "record %zu has a negative weight", index + 1);
        }
        if (c != 0.0 && c != 1.0) {
            return set_error(E_BAD_INPUT,
                             "record %zu has an illegal group marker", index + 1);
        }
    } else {
        if (c < 0.0) {
            return set_error(E_BAD_INPUT,
                             "record %zu has a negative weight", index + 1);
        }
    }
    return E_OK;
}

static int finite_double_range(long double x)
{
    return isfinite(x) && x <= (long double)DBL_MAX &&
           x >= -(long double)DBL_MAX;
}

/*
 * Grouped energy distance, normalized energy and midpoint-CDF CVM.
 *
 * The sorted sweep keeps prefix masses and prefix first moments.  At each
 * merged support value it counts every distinct-value pair exactly once.
 */
static int compute_grouped(GNode *g, size_t m, EnergyResult *out)
{
    if (m == 0)
        return set_error(E_DOMAIN, "grouped input has no positive-weight record");

    uint32_t count[2] = {0, 0};
    double max_weight[2] = {0.0, 0.0};

    for (size_t i = 0; i < m; ++i) {
        uint32_t group = g[i].group;
        if (group > 1)
            return set_error(E_BAD_INPUT, "illegal group marker");
        if (g[i].weight > 0.0) {
            ++count[group];
            if (g[i].weight > max_weight[group])
                max_weight[group] = g[i].weight;
        }
    }

    if (count[0] == 0 || count[1] == 0) {
        return set_error(E_DOMAIN,
                         "grouped input requires at least one positive-weight record "
                         "in each group");
    }

    /*
     * Remove the common baseline before moment sweeps.  Only differences and
     * ordering matter, and this prevents cancellation for readings recorded
     * far from zero.
     */
    double min_value = g[0].value;
    for (size_t i = 1; i < m; ++i) {
        if (g[i].value < min_value)
            min_value = g[i].value;
    }
    for (size_t i = 0; i < m; ++i) {
        g[i].value -= min_value;
        if (!isfinite(g[i].value))
            return set_error(E_OVERFLOW, "grouped value range exceeds finite float64");
    }

    /*
     * Scale each group by its largest weight before summing.  This avoids
     * overflow in a large common weight unit and makes weight-unit changes
     * reduce to the same normalized probabilities.
     */
    long double qsum[2] = {0.0L, 0.0L};
    for (size_t i = 0; i < m; ++i) {
        uint32_t group = g[i].group;
        double q = g[i].weight / max_weight[group];
        g[i].weight = q;
        qsum[group] += (long double)q;
    }
    for (size_t i = 0; i < m; ++i) {
        uint32_t group = g[i].group;
        g[i].weight = (double)((long double)g[i].weight / qsum[group]);
        if (!isfinite(g[i].weight) || g[i].weight <= 0.0)
            return set_error(E_OVERFLOW, "weight normalization is outside finite range");
    }

    qsort(g, m, sizeof(GNode), cmp_group);

    long double pre0 = 0.0L, pre1 = 0.0L, preh = 0.0L;
    long double pre_v0 = 0.0L, pre_v1 = 0.0L, pre_vh = 0.0L;
    long double left0 = 0.0L, left1 = 0.0L, lefth = 0.0L;
    long double cross = 0.0L, cvm = 0.0L;
    size_t support = 0;

    for (size_t i = 0; i < m;) {
        size_t j = i + 1;
        double value = g[i].value;
        while (j < m && g[j].value == value)
            ++j;

        long double atom0 = 0.0L, atom1 = 0.0L;
        for (size_t k = i; k < j; ++k) {
            if (g[k].group == 0)
                atom0 += (long double)g[k].weight;
            else
                atom1 += (long double)g[k].weight;
        }

        long double v = (long double)value;
        left0 += atom0 * (v * pre0 - pre_v0);
        left1 += atom1 * (v * pre1 - pre_v1);
        cross += atom0 * (v * pre1 - pre_v1)
               + atom1 * (v * pre0 - pre_v0);

        long double atomh = (atom0 + atom1) * 0.5L;
        lefth += atomh * (v * preh - pre_vh);

        long double f0_mid = pre0 + atom0 * 0.5L;
        long double f1_mid = pre1 + atom1 * 0.5L;
        long double diff = f0_mid - f1_mid;
        cvm += atomh * diff * diff;

        pre0 += atom0;
        pre1 += atom1;
        preh += atomh;
        pre_v0 += atom0 * v;
        pre_v1 += atom1 * v;
        pre_vh += atomh * v;
        ++support;
        i = j;
    }

    long double within0 = 2.0L * left0;
    long double within1 = 2.0L * left1;
    long double denominator = 2.0L * lefth;
    long double energy = 2.0L * cross - within0 - within1;
    long double energy_scale =
        fabsl(2.0L * cross) + fabsl(within0) + fabsl(within1);

    if (energy < 0.0L && energy > -1.0e-15L * energy_scale)
        energy = 0.0L;

    if (!finite_double_range(energy))
        return set_error(E_OVERFLOW, "absolute energy distance exceeds finite float64");

    out->metric[0] = (double)energy;
    out->positive = m;

    if (support < 2 || !(denominator > 0.0L) || !isfinite(denominator)) {
        out->metric[1] = NAN;
    } else {
        long double normalized = energy / denominator;
        if (!finite_double_range(normalized))
            return set_error(E_OVERFLOW, "normalized energy is outside finite float64");
        out->metric[1] = (double)normalized;
    }

    if (support < 2) {
        out->metric[2] = NAN;
    } else {
        if (cvm < 0.0L && cvm > -1.0e-18L)
            cvm = 0.0L;
        if (!finite_double_range(cvm))
            return set_error(E_OVERFLOW, "Cramér–von Mises statistic is outside finite float64");
        out->metric[2] = (double)cvm;
    }

    return E_OK;
}

/*
 * Weighted row means of a one-dimensional absolute-distance matrix.  The two
 * sorted passes use prefix and suffix moments and never expand a translated
 * coordinate around its original baseline.
 */
static void weighted_row_means(const PNode *p, const uint32_t *order,
                                size_t m, int use_y, double *out)
{
    long double prefix_w = 0.0L;
    long double prefix_v = 0.0L;

    for (size_t k = 0; k < m; ++k) {
        uint32_t id = order[k];
        long double v = use_y ? (long double)p[id].y : (long double)p[id].x;
        long double w = (long double)p[id].w;

        out[id] = (double)(v * prefix_w - prefix_v);
        prefix_w += w;
        prefix_v += w * v;
    }

    long double suffix_w = 0.0L;
    long double suffix_v = 0.0L;

    for (size_t k = m; k > 0; --k) {
        size_t pos = k - 1;
        uint32_t id = order[pos];
        long double v = use_y ? (long double)p[id].y : (long double)p[id].x;
        long double w = (long double)p[id].w;
        long double right = suffix_v - v * suffix_w;
        long double value = (long double)out[id] + right;

        out[id] = (double)value;
        suffix_w += w;
        suffix_v += w * v;
    }
}

/* Orderable 64-bit key for finite IEEE-754 doubles (including negatives). */
static uint64_t double_sort_bits(double value)
{
    uint64_t bits;
    memcpy(&bits, &value, sizeof(bits));
    const uint64_t sign_bit = UINT64_C(0x8000000000000000);
    if (bits & sign_bit)
        return ~bits;
    return bits ^ sign_bit;
}

static void radix_sort_paired(const PNode *p, int use_y, size_t n,
                              uint32_t *order, uint32_t *temp)
{
    for (size_t i = 0; i < n; ++i)
        order[i] = (uint32_t)i;

    uint32_t *src = order;
    uint32_t *dst = temp;

    for (int pass = 0; pass < 4; ++pass) {
        uint32_t count[65536];
        memset(count, 0, sizeof(count));
        int shift = pass * 16;

        for (size_t i = 0; i < n; ++i) {
            double key = use_y ? p[i].y : p[i].x;
            uint64_t bits = double_sort_bits(key);
            uint32_t digit = (uint32_t)((bits >> shift) & UINT64_C(0xffff));
            ++count[digit];
        }

        uint32_t position = 0;
        for (size_t digit = 0; digit < 65536; ++digit) {
            uint32_t current = count[digit];
            count[digit] = position;
            position += current;
        }

        for (size_t i = 0; i < n; ++i) {
            uint32_t id = src[i];
            double key = use_y ? p[id].y : p[id].x;
            uint64_t bits = double_sort_bits(key);
            uint32_t digit = (uint32_t)((bits >> shift) & UINT64_C(0xffff));
            dst[count[digit]++] = id;
        }

        uint32_t *swap = src;
        src = dst;
        dst = swap;
    }

    if (src != order)
        memcpy(order, src, n * sizeof(uint32_t));
}

typedef struct {
    double weight;
    double y;
    double x;
    double xy;
} FenwickNode;

/*
 * Compute U = sum over unordered pairs in x-order of
 * p_i p_j (x_j-x_i) |y_j-y_i|.  The x sweep is already sorted; a Fenwick
 * tree over compressed y maintains the four moments needed by the bilinear
 * absolute-distance expansion.  The ordered kernel is 2*U because diagonals
 * are zero.
 */
static int weighted_xy_kernel(const PNode *p, const uint32_t *x_order,
                               const uint32_t *y_rank, size_t m, size_t y_count,
                               long double *unordered_sum)
{
    if (y_count + 1 > SIZE_MAX / sizeof(FenwickNode))
        return set_error(E_NOMEM, "Fenwick table is too large");

    FenwickNode *bit = calloc(y_count + 1, sizeof(FenwickNode));
    if (bit == NULL)
        return set_error(E_NOMEM, "out of memory for y Fenwick table");

    long double total_w = 0.0L, total_y = 0.0L;
    long double total_x = 0.0L, total_xy = 0.0L;
    long double sum = 0.0L, compensation = 0.0L;

    for (size_t k = 0; k < m; ++k) {
        uint32_t id = x_order[k];
        long double xj = (long double)p[id].x;
        long double yj = (long double)p[id].y;
        long double wj = (long double)p[id].w;
        size_t rank = (size_t)y_rank[id];

        long double low_w = 0.0L, low_y = 0.0L;
        long double low_x = 0.0L, low_xy = 0.0L;

        for (size_t idx = rank - 1; idx > 0; idx -= idx & (~idx + 1U)) {
            low_w += (long double)bit[idx].weight;
            low_y += (long double)bit[idx].y;
            low_x += (long double)bit[idx].x;
            low_xy += (long double)bit[idx].xy;
        }

        long double low =
            xj * yj * low_w - xj * low_y - yj * low_x + low_xy;

        long double high_w = total_w - low_w;
        long double high_y = total_y - low_y;
        long double high_x = total_x - low_x;
        long double high_xy = total_xy - low_xy;

        long double high =
            xj * high_y - xj * yj * high_w - high_xy + yj * high_x;

        long double pair_sum = low + high;
        long double scale = fabsl(low) + fabsl(high) + 1.0L;
        if (pair_sum < 0.0L && pair_sum > -1.0e-18L * scale)
            pair_sum = 0.0L;

        long double add = wj * pair_sum;
        long double y_kahan = add - compensation;
        long double next_sum = sum + y_kahan;
        compensation = (next_sum - sum) - y_kahan;
        sum = next_sum;

        total_w += wj;
        total_y += wj * yj;
        total_x += wj * xj;
        total_xy += wj * xj * yj;

        for (size_t idx = rank; idx <= y_count; idx += idx & (~idx + 1U)) {
            bit[idx].weight += (double)wj;
            bit[idx].y += (double)(wj * yj);
            bit[idx].x += (double)(wj * xj);
            bit[idx].xy += (double)(wj * xj * yj);
        }
    }

    free(bit);
    *unordered_sum = sum;
    return E_OK;
}

static long double stable_nonnegative(long double x, long double scale)
{
    long double tolerance = 1.0e-14L * (scale > 1.0L ? scale : 1.0L);
    if (x < 0.0L && x > -tolerance)
        return 0.0L;
    return x;
}

static int compute_paired(PNode *p, size_t m, EnergyResult *out)
{
    if (m == 0)
        return set_error(E_DOMAIN, "paired input has no positive-weight record");
    if (m > UINT32_MAX)
        return set_error(E_DOMAIN, "too many paired records");

    double max_weight = 0.0;
    for (size_t i = 0; i < m; ++i) {
        if (p[i].w > max_weight)
            max_weight = p[i].w;
    }

    long double qsum = 0.0L;
    for (size_t i = 0; i < m; ++i) {
        double q = p[i].w / max_weight;
        p[i].w = q;
        qsum += (long double)q;
    }
    for (size_t i = 0; i < m; ++i) {
        p[i].w = (double)((long double)p[i].w / qsum);
        if (!isfinite(p[i].w) || p[i].w <= 0.0)
            return set_error(E_OVERFLOW, "weight normalization is outside finite float64");
    }

    /*
     * Translating both axes by their minima is an exact-equivalent baseline
     * change for the pairwise distances and prevents large absolute baselines
     * from contaminating moment expansions.
     */
    double min_x = p[0].x;
    double min_y = p[0].y;
    for (size_t i = 1; i < m; ++i) {
        if (p[i].x < min_x)
            min_x = p[i].x;
        if (p[i].y < min_y)
            min_y = p[i].y;
    }
    for (size_t i = 0; i < m; ++i) {
        p[i].x -= min_x;
        p[i].y -= min_y;
        if (!isfinite(p[i].x) || !isfinite(p[i].y))
            return set_error(E_OVERFLOW,
                             "paired distance exceeds finite float64");
    }

    uint32_t *order_x = malloc(m * sizeof(uint32_t));
    uint32_t *order_y = malloc(m * sizeof(uint32_t));
    uint32_t *y_rank = malloc(m * sizeof(uint32_t));
    if (order_x == NULL || order_y == NULL || y_rank == NULL) {
        free(order_x);
        free(order_y);
        free(y_rank);
        return set_error(E_NOMEM, "out of memory while sorting paired records");
    }

    radix_sort_paired(p, 0, m, order_x, y_rank);
    radix_sort_paired(p, 1, m, order_y, y_rank);

    size_t distinct_x = 1;
    for (size_t k = 1; k < m; ++k) {
        if (p[order_x[k]].x != p[order_x[k - 1]].x)
            ++distinct_x;
    }

    size_t distinct_y = 0;
    for (size_t k = 0; k < m; ++k) {
        uint32_t id = order_y[k];
        if (k == 0 || p[id].y != p[order_y[k - 1]].y)
            ++distinct_y;
        y_rank[id] = (uint32_t)distinct_y;
    }

    out->positive = m;
    if (distinct_x < 2 || distinct_y < 2) {
        /* Both metrics are undefined by the stated convention. */
        free(order_x);
        free(order_y);
        free(y_rank);
        return E_OK;
    }

    double *row_x = malloc(m * sizeof(double));
    double *row_y = malloc(m * sizeof(double));
    if (row_x == NULL || row_y == NULL) {
        free(row_x);
        free(row_y);
        free(order_x);
        free(order_y);
        free(y_rank);
        return set_error(E_NOMEM, "out of memory while computing row distances");
    }

    weighted_row_means(p, order_x, m, 0, row_x);
    weighted_row_means(p, order_y, m, 1, row_y);

    long double total_p = 0.0L;
    long double sum_x = 0.0L, sum_x2 = 0.0L;
    long double sum_y = 0.0L, sum_y2 = 0.0L;
    long double mean_abs_x = 0.0L, mean_abs_y = 0.0L;
    long double row_x2 = 0.0L, row_y2 = 0.0L;
    long double row_xy = 0.0L;

    for (size_t i = 0; i < m; ++i) {
        long double w = (long double)p[i].w;
        long double x = (long double)p[i].x;
        long double y = (long double)p[i].y;
        long double rx = (long double)row_x[i];
        long double ry = (long double)row_y[i];

        total_p += w;
        sum_x += w * x;
        sum_x2 += w * x * x;
        sum_y += w * y;
        sum_y2 += w * y * y;
        mean_abs_x += w * rx;
        mean_abs_y += w * ry;
        row_x2 += w * rx * rx;
        row_y2 += w * ry * ry;
        row_xy += w * rx * ry;
    }

    free(row_x);
    free(row_y);
    free(order_y);

    long double unordered_xy = 0.0L;
    int kernel_rc = weighted_xy_kernel(p, order_x, y_rank, m,
                                      distinct_y, &unordered_xy);
    free(order_x);
    free(y_rank);
    if (kernel_rc != E_OK)
        return kernel_rc;

    long double kernel_xx =
        2.0L * (total_p * sum_x2 - sum_x * sum_x);
    long double kernel_yy =
        2.0L * (total_p * sum_y2 - sum_y * sum_y);
    long double kernel_xy = 2.0L * unordered_xy;

    /*
     * Double-centering expansion:
     *   V_ab = K_ab - 2 * sum_i p_i rA_i rB_i + meanA * meanB.
     */
    long double vxx = kernel_xx - 2.0L * row_x2 + mean_abs_x * mean_abs_x;
    long double vyy = kernel_yy - 2.0L * row_y2 + mean_abs_y * mean_abs_y;
    long double vxy = kernel_xy - 2.0L * row_xy + mean_abs_x * mean_abs_y;

    vxx = stable_nonnegative(vxx, fabsl(kernel_xx) + 2.0L * fabsl(row_x2)
                                         + fabsl(mean_abs_x * mean_abs_x));
    vyy = stable_nonnegative(vyy, fabsl(kernel_yy) + 2.0L * fabsl(row_y2)
                                         + fabsl(mean_abs_y * mean_abs_y));

    if (!isfinite(vxx) || !isfinite(vyy) || !isfinite(vxy) ||
        !isfinite(kernel_xy)) {
        return set_error(E_OVERFLOW, "paired distance statistic is outside finite float64");
    }

    long double denominator = sqrtl(fmaxl(vxx, 0.0L) * fmaxl(vyy, 0.0L));
    if (!(denominator > 0.0L) || !isfinite(denominator)) {
        out->metric[0] = NAN;
        out->metric[1] = NAN;
        return E_OK;
    }

    long double normalized = vxy / denominator;
    if (normalized < 0.0L && normalized > -1.0e-12L)
        normalized = 0.0L;
    if (normalized > 1.0L && normalized < 1.0e-12L + 1.0L)
        normalized = 1.0L;
    if (!isfinite(normalized) || normalized > (long double)DBL_MAX ||
        normalized < -(long double)DBL_MAX) {
        return set_error(E_OVERFLOW, "normalized distance correlation is outside finite float64");
    }

    long double distance_correlation = sqrtl(fmaxl(normalized, 0.0L));
    out->metric[1] = (double)normalized;
    out->metric[0] = (double)distance_correlation;
    out->positive = m;
    return E_OK;
}

int energy_rows(const double *rows, size_t n, size_t mode, EnergyResult *out)
{
    clear_error();
    if (out == NULL)
        return set_error(E_ARG, "null result pointer");
    init_result(out, n, mode <= 1 ? mode : 0);

    if (mode > 1)
        return set_error(E_HEADER, "mode must be 0 (grouped) or 1 (paired)");
    if (rows == NULL)
        return set_error(E_ARG, "null observation array");
    if (n == 0)
        return set_error(E_DOMAIN, "at least one record is required");
    if (n > SIZE_MAX / sizeof(GNode))
        return set_error(E_NOMEM, "record count is too large");

    if (mode == 0) {
        GNode *g = malloc(n * sizeof(GNode));
        if (g == NULL)
            return set_error(E_NOMEM, "out of memory for grouped records");

        size_t m = 0;
        for (size_t i = 0; i < n; ++i) {
            const double *r = rows + 3 * i;
            int rc = check_triple(r[0], r[1], r[2], 0, i);
            if (rc != E_OK) {
                free(g);
                return rc;
            }
            if (r[1] > 0.0) {
                g[m].value = r[0];
                g[m].weight = r[1];
                g[m].group = (uint32_t)r[2];
                g[m].id = (uint32_t)i;
                ++m;
            }
        }

        out->positive = m;
        int rc = compute_grouped(g, m, out);
        free(g);
        return rc;
    }

    PNode *p = malloc(n * sizeof(PNode));
    if (p == NULL)
        return set_error(E_NOMEM, "out of memory for paired records");

    size_t m = 0;
    for (size_t i = 0; i < n; ++i) {
        const double *r = rows + 3 * i;
        int rc = check_triple(r[0], r[1], r[2], 1, i);
        if (rc != E_OK) {
            free(p);
            return rc;
        }
        if (r[2] > 0.0) {
            p[m].x = r[0];
            p[m].y = r[1];
            p[m].w = r[2];
            ++m;
        }
    }

    out->positive = m;
    int rc = compute_paired(p, m, out);
    free(p);
    return rc;
}

int energy_file(const char *path, size_t shard, EnergyResult *out)
{
    clear_error();
    if (path == NULL)
        return set_error(E_ARG, "null file path");
    if (out == NULL)
        return set_error(E_ARG, "null result pointer");
    if (shard == 0)
        return set_error(E_ARG, "shard_rows must be a positive integer");

    FILE *file = fopen(path, "rb");
    if (file == NULL)
        return set_error(E_IO, "cannot open %s: %s", path, strerror(errno));

    struct stat st;
    if (fstat(fileno(file), &st) != 0) {
        int saved_errno = errno;
        fclose(file);
        return set_error(E_IO, "cannot stat %s: %s", path, strerror(saved_errno));
    }

    char magic[8];
    unsigned char header[16];
    if (fread(magic, 1, sizeof(magic), file) != sizeof(magic) ||
        fread(header, 1, sizeof(header), file) != sizeof(header)) {
        fclose(file);
        return set_error(E_IO, "cannot read the 24-byte header of %s", path);
    }

    if (memcmp(magic, "ENERG01", 8) != 0) {
        fclose(file);
        return set_error(E_HEADER, "bad magic number in %s", path);
    }

    uint64_t n64 = le_read64(header);
    uint64_t mode64 = le_read64(header + 8);
    if (n64 == 0) {
        fclose(file);
        return set_error(E_HEADER, "record count must be positive");
    }
    if (mode64 > 1) {
        fclose(file);
        return set_error(E_HEADER, "header mode must be 0 or 1");
    }
    if (n64 > (UINT64_MAX - 24U) / 24U) {
        fclose(file);
        return set_error(E_HEADER, "declared file length overflows");
    }

    uint64_t expected_size = 24U + 24U * n64;
    if ((uint64_t)st.st_size != expected_size) {
        fclose(file);
        return set_error(E_HEADER,
                         "file length %lld does not match declared length %llu",
                         (long long)st.st_size, (unsigned long long)expected_size);
    }
    if (n64 > SIZE_MAX) {
        fclose(file);
        return set_error(E_DOMAIN, "record count exceeds address space");
    }

    size_t n = (size_t)n64;
    size_t chunk_capacity = shard < n ? shard : n;
    /*
     * The logical shard size may be the whole file, but the physical parse
     * buffer is capped.  Global sorting/statistics make chunk boundaries
     * irrelevant to the result while keeping peak memory independent of the
     * requested shard size.
     */
    if (chunk_capacity > ENERGY_READ_CHUNK_ROWS)
        chunk_capacity = ENERGY_READ_CHUNK_ROWS;
    double *buffer = malloc(chunk_capacity * 3U * sizeof(double));
    if (buffer == NULL) {
        fclose(file);
        return set_error(E_NOMEM, "out of memory for shard read buffer");
    }

    int result_code;
    if (mode64 == 0) {
        GNode *g = malloc(n * sizeof(GNode));
        if (g == NULL) {
            free(buffer);
            fclose(file);
            return set_error(E_NOMEM, "out of memory for grouped records");
        }

        size_t m = 0;
        size_t done = 0;
        int read_ok = 1;

        while (done < n) {
            size_t want = n - done;
            if (want > chunk_capacity)
                want = chunk_capacity;
            size_t got = fread(buffer, 3U * sizeof(double), want, file);
            if (got != want) {
                read_ok = 0;
                break;
            }

            for (size_t k = 0; k < got; ++k) {
                const double *r = buffer + 3 * k;
                size_t index = done + k;
                int rc = check_triple(r[0], r[1], r[2], 0, index);
                if (rc != E_OK) {
                    read_ok = 0;
                    result_code = rc;
                    break;
                }
                if (r[1] > 0.0) {
                    g[m].value = r[0];
                    g[m].weight = r[1];
                    g[m].group = (uint32_t)r[2];
                    g[m].id = (uint32_t)index;
                    ++m;
                }
            }
            if (!read_ok)
                break;
            done += got;
        }

        free(buffer);
        if (!read_ok) {
            free(g);
            fclose(file);
            if (g_error[0] == '\0')
                result_code = set_error(E_IO, "short read while parsing %s", path);
            return result_code;
        }
        if (fclose(file) != 0) {
            free(g);
            return set_error(E_IO, "cannot close %s: %s", path, strerror(errno));
        }

        init_result(out, n, 0);
        out->positive = m;
        result_code = compute_grouped(g, m, out);
        free(g);
        return result_code;
    }

    PNode *p = malloc(n * sizeof(PNode));
    if (p == NULL) {
        free(buffer);
        fclose(file);
        return set_error(E_NOMEM, "out of memory for paired records");
    }

    size_t m = 0;
    size_t done = 0;
    int read_ok = 1;
    int read_code = E_IO;

    while (done < n) {
        size_t want = n - done;
        if (want > chunk_capacity)
            want = chunk_capacity;
        size_t got = fread(buffer, 3U * sizeof(double), want, file);
        if (got != want) {
            read_ok = 0;
            read_code = set_error(E_IO, "short read while parsing %s", path);
            break;
        }

        for (size_t k = 0; k < got; ++k) {
            const double *r = buffer + 3 * k;
            size_t index = done + k;
            int rc = check_triple(r[0], r[1], r[2], 1, index);
            if (rc != E_OK) {
                read_ok = 0;
                read_code = rc;
                break;
            }
            if (r[2] > 0.0) {
                p[m].x = r[0];
                p[m].y = r[1];
                p[m].w = r[2];
                ++m;
            }
        }
        if (!read_ok)
            break;
        done += got;
    }

    free(buffer);
    if (!read_ok) {
        free(p);
        fclose(file);
        return read_code;
    }
    if (fclose(file) != 0) {
        free(p);
        return set_error(E_IO, "cannot close %s: %s", path, strerror(errno));
    }

    init_result(out, n, 1);
    out->positive = m;
    result_code = compute_paired(p, m, out);
    free(p);
    return result_code;
}
