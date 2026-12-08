#include "core.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

static double correlation(double xx, double yy, double xy) {
    if (!(xx > 0.0 && yy > 0.0)) return 0.0;
    return fmax(-1.0, fmin(1.0, (xy / sqrt(xx)) / sqrt(yy)));
}

typedef struct {
    uint32_t group;
    double x, y, w;
} Observation;

static int group_order(const void *left, const void *right) {
    uint32_t a = ((const Observation *)left)->group;
    uint32_t b = ((const Observation *)right)->group;
    return (a > b) - (a < b);
}

static int partial(const Span *spans, size_t count, double max_w,
                   double sx, double sy, double *answer) {
    (void)max_w;
    (void)sx;
    (void)sy;
    double xx = 0.0, yy = 0.0, xy = 0.0;
    for (size_t s = 0; s < count; s++) {
        Span a = spans[s];
        if (!a.n) continue;
        Observation *sorted = malloc(a.n * sizeof(*sorted));
        if (!sorted) return CORR_MEMORY;
        for (size_t i = 0; i < a.n; i++)
            sorted[i] = (Observation){a.group[i], a.x[i], a.y[i], a.w[i]};
        qsort(sorted, a.n, sizeof(*sorted), group_order);
        for (size_t i = 0; i < a.n;) {
            uint32_t group = sorted[i].group;
            double mass = 0.0, x = 0.0, y = 0.0, x2 = 0.0, y2 = 0.0, cross = 0.0;
            do {
                Observation row = sorted[i++];
                if (row.w == 0.0) continue;
                mass += row.w;
                x += row.w * row.x;
                y += row.w * row.y;
                x2 += row.w * row.x * row.x;
                y2 += row.w * row.y * row.y;
                cross += row.w * row.x * row.y;
            } while (i < a.n && sorted[i].group == group);
            if (mass > 0.0) {
                xx += x2 - x * x / mass;
                yy += y2 - y * y / mass;
                xy += cross - x * y / mass;
            }
        }
        free(sorted);
    }
    *answer = correlation(xx, yy, xy);
    return CORR_OK;
}

static uint64_t sort_key(double value) {
    uint64_t bits = 0;
    if (value != 0.0) memcpy(&bits, &value, sizeof(bits));
    const uint64_t sign = UINT64_C(1) << 63;
    return bits ^ (bits & sign ? UINT64_MAX : sign);
}

typedef struct {
    uint64_t key;
    uint32_t row;
} RankKey;

static int rank_order(const void *left, const void *right) {
    const RankKey *a = left, *b = right;
    if (a->key != b->key) return (a->key > b->key) - (a->key < b->key);
    return (a->row > b->row) - (a->row < b->row);
}

static int order(const uint64_t *keys, uint32_t *out, size_t n) {
    RankKey *ordered = malloc(n * sizeof(*ordered));
    if (!ordered) return 0;
    for (size_t i = 0; i < n; i++) ordered[i] = (RankKey){keys[i], (uint32_t)i};
    qsort(ordered, n, sizeof(*ordered), rank_order);
    for (size_t i = 0; i < n; i++) out[i] = ordered[i].row;
    free(ordered);
    return 1;
}

static size_t tie_end(const uint64_t *keys, const uint32_t *rows, size_t from, size_t n) {
    size_t to = from + 1;
    while (to < n && keys[rows[from]] == keys[rows[to]]) to++;
    return to;
}

static double prefix(const double *tree, size_t p) {
    double total = 0.0;
    for (; p; p &= p - 1) total += tree[p];
    return total;
}

static void insert(double *tree, size_t bins, size_t p, double weight) {
    for (; p <= bins; p += p & (0 - p)) tree[p] += weight;
}

static double sum_pairs(const uint64_t *keys, const uint32_t *rows, const uint32_t *bins,
                        const double *w, double *tree, size_t n, size_t levels, int reverse) {
    (void)keys;
    double total = 0.0;
    for (size_t from = 0; from < n;) {
        size_t to = from + 1;
        for (size_t i = from; i < to; i++) {
            size_t row = rows[i], b = bins[row];
            size_t position = reverse ? levels - b : b + 1;
            total += w[row] * prefix(tree, position - 1);
        }
        for (size_t i = from; i < to; i++) {
            size_t row = rows[i], b = bins[row];
            insert(tree, levels, reverse ? levels - b : b + 1, w[row]);
        }
        from = to;
    }
    return total;
}

static int ranks(const Span *spans, size_t count, double max_w, size_t n, Report *out) {
    uint64_t *keys = malloc(n * sizeof(*keys));
    double *w = malloc(n * sizeof(*w)), *yrank = NULL, *tree = NULL;
    uint32_t *rows = malloc(n * sizeof(*rows));
    uint32_t *bins = malloc(n * sizeof(*bins));
    int status = CORR_MEMORY;
    if (!keys || !w || !rows || !bins) goto done;
    size_t r = 0;
    double total = 0.0;
    for (size_t s = 0; s < count; s++) {
        Span a = spans[s];
        for (size_t i = 0; i < a.n; i++) {
            if (a.w[i] == 0.0) continue;
            keys[r] = sort_key(a.y[i]);
            w[r] = a.w[i] / max_w;
            total += w[r++];
        }
    }
    if (!order(keys, rows, n)) goto done;
    size_t levels = 0;
    for (size_t from = 0; from < n;) {
        size_t to = tie_end(keys, rows, from, n);
        for (size_t i = from; i < to; i++) bins[rows[i]] = (uint32_t)levels;
        levels++;
        from = to;
    }
    if (levels == 1) {
        status = CORR_OK;
        goto done;
    }
    yrank = malloc(levels * sizeof(*yrank));
    tree = calloc(levels + 1, sizeof(*tree));
    if (!yrank || !tree) goto done;
    for (size_t from = 0; from < n;) {
        size_t to = tie_end(keys, rows, from, n);
        yrank[bins[rows[from]]] = ((double)from + (double)to - 1.0) * 0.5;
        from = to;
    }

    r = 0;
    for (size_t s = 0; s < count; s++) {
        Span a = spans[s];
        for (size_t i = 0; i < a.n; i++)
            if (a.w[i] != 0.0) keys[r++] = sort_key(a.x[i]);
    }
    if (!order(keys, rows, n)) goto done;
    if (keys[rows[0]] == keys[rows[n - 1]]) {
        status = CORR_OK;
        goto done;
    }
    double average_x = 0.0, average_y = 0.0;
    for (size_t i = 0; i < n; i++) {
        size_t row = rows[i];
        average_x += w[row] * (double)i;
        average_y += w[row] * yrank[bins[row]];
    }
    average_x /= total;
    average_y /= total;
    double xx = 0.0, yy = 0.0, xy = 0.0;
    for (size_t i = 0; i < n; i++) {
        size_t row = rows[i];
        double x = (double)i - average_x;
        double y = yrank[bins[row]] - average_y;
        xx += w[row] * x * x;
        yy += w[row] * y * y;
        xy += w[row] * x * y;
    }
    out->spearman = correlation(xx, yy, xy);
    double concordant = sum_pairs(keys, rows, bins, w, tree, n, levels, 0);
    memset(tree, 0, (levels + 1) * sizeof(*tree));
    double discordant = sum_pairs(keys, rows, bins, w, tree, n, levels, 1);
    if (concordant + discordant > 0.0)
        out->concordance = concordant / (concordant + discordant);
    status = CORR_OK;

done:
    free(tree);
    free(yrank);
    free(bins);
    free(rows);
    free(w);
    free(keys);
    return status;
}

static double column_scale(double maximum) {
    if (maximum == 0.0) return 1.0;
    int exponent;
    frexp(maximum, &exponent);
    if (exponent > 450) return scalbn(1.0, -exponent);
    if (exponent < -450) return scalbn(1.0, exponent < -1022 ? 1022 : -exponent);
    return 1.0;
}

int corr_report(const Span *spans, size_t count, Report *out) {
    *out = (Report){0};
    double max_w = 0.0, max_x = 0.0, max_y = 0.0;
    size_t n = 0;
    for (size_t s = 0; s < count; s++) {
        Span a = spans[s];
        for (size_t i = 0; i < a.n; i++) {
            double w = a.w[i], x = a.x[i], y = a.y[i];
            if (!isfinite(w) || w < 0.0 || !isfinite(x) || !isfinite(y)) return CORR_INPUT;
            if (w == 0.0) continue;
            if (++n >= UINT32_MAX || n > SIZE_MAX / sizeof(uint64_t)) return CORR_MEMORY;
            if (w > max_w) max_w = w;
            if (fabs(x) > max_x) max_x = fabs(x);
            if (fabs(y) > max_y) max_y = fabs(y);
        }
    }
    if (!n) return CORR_INPUT;
    out->count = n;
    if (n == 1) return CORR_OK;
    int status = partial(spans, count, max_w, column_scale(max_x), column_scale(max_y), &out->partial);
    return status == CORR_OK ? ranks(spans, count, max_w, n, out) : status;
}

static uint64_t random_word(uint64_t *state) {
    uint64_t x = *state;
    x ^= x >> 12;
    x ^= x << 25;
    x ^= x >> 27;
    *state = x;
    return x * UINT64_C(2685821657736338717);
}

void corr_fixture(double *x, double *y, double *w, uint32_t *group, size_t n) {
    uint64_t seed = UINT64_C(0x9e3779b97f4a7c15);
    for (size_t i = 0; i < n; i++) {
        uint64_t a = random_word(&seed), b = random_word(&seed);
        uint32_t bucket = (uint32_t)(a & 4095);
        uint32_t signal = (uint32_t)((a >> 16) & 8191);
        x[i] = 1e12 + (double)(bucket * 8 + signal);
        y[i] = -1e12 + (double)(bucket * 5 + 2 * signal + (b & 16383));
        w[i] = (double)(1 + ((b >> 16) % 31));
        group[i] = bucket * UINT32_C(104729);
    }
}
