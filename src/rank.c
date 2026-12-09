#include "rank.h"

#include <float.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define RADIX_BITS 16u
#define RADIX_BUCKETS (1u << RADIX_BITS)
#define RADIX_MASK (RADIX_BUCKETS - 1u)
#define FILE_CHUNK_MAX 65536u

/* Map a double to a uint64 whose natural order matches the double order.
   Input is finite and -0.0 has been normalized to +0.0 by the caller. */
static uint64_t order_key(double v) {
    uint64_t bits;
    memcpy(&bits, &v, sizeof bits);
    return bits & UINT64_C(0x8000000000000000) ? ~bits
                                               : bits | UINT64_C(0x8000000000000000);
}

/* LSD radix sort of the value/index arrays in tandem, four stable passes of
   sixteen bits.  Counts and positions fit in uint32_t because n does. */
static void radix_sort(double *v, uint32_t *idx, double *tmp_v, uint32_t *tmp_idx,
                       size_t n, uint32_t *counts) {
    double *sv = v, *dv = tmp_v;
    uint32_t *si = idx, *di = tmp_idx;
    for (unsigned shift = 0; shift < 64; shift += RADIX_BITS) {
        memset(counts, 0, RADIX_BUCKETS * sizeof *counts);
        uint64_t first = (order_key(sv[0]) >> shift) & RADIX_MASK;
        int uniform = 1;
        for (size_t i = 0; i < n; i++) {
            uint64_t digit = (order_key(sv[i]) >> shift) & RADIX_MASK;
            counts[digit]++;
            uniform &= digit == first;
        }
        if (uniform) continue;
        uint32_t sum = 0;
        for (unsigned b = 0; b < RADIX_BUCKETS; b++) {
            uint32_t c = counts[b];
            counts[b] = sum;
            sum += c;
        }
        for (size_t i = 0; i < n; i++) {
            uint64_t digit = (order_key(sv[i]) >> shift) & RADIX_MASK;
            uint32_t pos = counts[digit]++;
            dv[pos] = sv[i];
            di[pos] = si[i];
        }
        double *swap_v = sv;
        sv = dv;
        dv = swap_v;
        uint32_t *swap_i = si;
        si = di;
        di = swap_i;
    }
    if (sv != v) {
        memcpy(v, sv, n * sizeof *v);
        memcpy(idx, si, n * sizeof *idx);
    }
}

typedef struct {
    size_t m;      /* positive-weight rows ingested */
    double *w;     /* weight per positive row */
    double *y;     /* y value per positive row (x lives in v) */
    double *rx;    /* mid-rank of x per positive row */
    double *v;     /* column values being sorted */
    uint32_t *idx; /* original row of each value */
    double *tmp_v;
    uint32_t *tmp_idx;
    uint32_t *counts;
} Work;

static void work_free(Work *work) {
    free(work->w);
    free(work->y);
    free(work->rx);
    free(work->v);
    free(work->idx);
    free(work->tmp_v);
    free(work->tmp_idx);
    free(work->counts);
    memset(work, 0, sizeof *work);
}

static int work_init(Work *work, size_t cap) {
    memset(work, 0, sizeof *work);
    work->w = malloc(cap * sizeof *work->w);
    work->y = malloc(cap * sizeof *work->y);
    work->rx = malloc(cap * sizeof *work->rx);
    work->v = malloc(cap * sizeof *work->v);
    work->idx = malloc(cap * sizeof *work->idx);
    work->tmp_v = malloc(cap * sizeof *work->tmp_v);
    work->tmp_idx = malloc(cap * sizeof *work->tmp_idx);
    work->counts = malloc(RADIX_BUCKETS * sizeof *work->counts);
    if (!work->w || !work->y || !work->rx || !work->v || !work->idx
        || !work->tmp_v || !work->tmp_idx || !work->counts) {
        work_free(work);
        return RANK_MEMORY;
    }
    return RANK_OK;
}

static int work_push(Work *work, double x, double y, double w) {
    if (!isfinite(x) || !isfinite(y) || !isfinite(w) || w < 0) return RANK_INVALID;
    if (w == 0) return RANK_OK;
    size_t j = work->m++;
    work->w[j] = w;
    work->y[j] = y + 0.0; /* folds -0.0 into +0.0, leaves every other value */
    work->v[j] = x + 0.0;
    work->idx[j] = (uint32_t)j;
    return RANK_OK;
}

/* Walk the sorted column, assigning weighted mid-ranks and accumulating the
   rank variance, the weighted median interval and (for y) the covariance.
   With is_y set, rx must already hold the x mid-ranks. */
static void pass_column(Work *work, long double total, int is_y,
                        long double *var_out, long double *cov_out,
                        double *median_out, size_t *groups_out) {
    radix_sort(work->v, work->idx, work->tmp_v, work->tmp_idx, work->m, work->counts);
    long double half = total / 2;
    long double cum = 0;   /* weight strictly below the current tie group */
    long double var = 0;
    long double cov = 0;
    double lo = 0, hi = 0; /* weighted median interval endpoints */
    int have_lo = 0;
    size_t groups = 0;
    size_t i = 0;
    while (i < work->m) {
        double v = work->v[i];
        size_t j = i + 1;
        while (j < work->m && work->v[j] == v) j++;
        long double wg = 0;
        for (size_t k = i; k < j; k++) wg += work->w[work->idx[k]];
        if (cum <= half) hi = v; /* last value with W(v' < v) <= W/2 */
        long double r = (cum + wg / 2) / total;
        cum += wg;
        if (!have_lo && cum >= half) { /* first value with W(v' <= v) >= W/2 */
            lo = v;
            have_lo = 1;
        }
        long double d = r - 0.5L;
        var += wg * d * d;
        if (is_y) {
            for (size_t k = i; k < j; k++) {
                uint32_t idx = work->idx[k];
                cov += (long double)work->w[idx] * ((long double)work->rx[idx] - 0.5L) * d;
            }
        } else {
            double rank = (double)r;
            for (size_t k = i; k < j; k++) work->rx[work->idx[k]] = rank;
        }
        groups++;
        i = j;
    }
    *var_out = var;
    if (cov_out) *cov_out = cov;
    *median_out = lo / 2 + hi / 2; /* midpoint, halving first avoids overflow */
    *groups_out = groups;
}

static int compute(Work *work, uint64_t n, RankResult *out) {
    if (!work->m) return RANK_INVALID; /* no positive weight anywhere */
    long double total = 0;
    for (size_t j = 0; j < work->m; j++) total += work->w[j];
    if (!isfinite(total)) { /* keep the weight sum inside long double range */
        double peak = 0;
        for (size_t j = 0; j < work->m; j++)
            if (work->w[j] > peak) peak = work->w[j];
        total = 0;
        for (size_t j = 0; j < work->m; j++) total += work->w[j] /= peak;
    }
    long double vx, vy, cov;
    double median_x, median_y;
    size_t groups_x, groups_y;
    pass_column(work, total, 0, &vx, NULL, &median_x, &groups_x);
    for (size_t j = 0; j < work->m; j++) { /* reload the sort keys with y */
        work->v[j] = work->y[j];
        work->idx[j] = (uint32_t)j;
    }
    pass_column(work, total, 1, &vy, &cov, &median_y, &groups_y);

    double var_x = (double)(vx / total);
    double var_y = (double)(vy / total);
    /* Degeneracy is decided by the mathematical variance, i.e. whether a
       column takes at least two distinct positive-weight values.  The
       unnormalized accumulators cancel the common 1/total factor in the
       correlation and the ratio, keeping both computable even when the
       normalized variances round down to zero. */
    int has_rho = groups_x >= 2 && groups_y >= 2;
    double rho = (double)(cov / (sqrtl(vx) * sqrtl(vy)));
    if (rho > 1) rho = 1;
    else if (rho < -1) rho = -1;
    long double ratio_ld = vx / vy;
    int has_ratio = groups_y >= 2 && fabsl(ratio_ld) <= DBL_MAX;
    double ratio = (double)ratio_ld;
    long double delta = (long double)median_x - (long double)median_y;
    if (!(fabsl(delta) <= DBL_MAX)) return RANK_RANGE;

    *out = (RankResult){
        .n = n, .positive = work->m,
        .rank_mean_x = 0.5, .rank_mean_y = 0.5,
        .rank_variance_x = var_x, .rank_variance_y = var_y,
        .median_delta = (double)delta,
        .rho_s = rho, .rank_variance_ratio = ratio,
        .has_rho = has_rho, .has_ratio = has_ratio,
    };
    return RANK_OK;
}

int rank_audit_buffer(const double *rows, size_t n, size_t shard_rows, RankResult *out) {
    if (!rows || !out || !n || n > UINT32_MAX || !shard_rows) return RANK_INVALID;
    Work work;
    int status = work_init(&work, n);
    if (status) return status;
    for (size_t i = 0; i < n; i++) {
        status = work_push(&work, rows[3 * i], rows[3 * i + 1], rows[3 * i + 2]);
        if (status) break;
    }
    if (!status) status = compute(&work, n, out);
    work_free(&work);
    return status;
}

int rank_audit_file(const char *path, size_t shard_rows, RankResult *out) {
    if (!path || !out || !shard_rows) return RANK_INVALID;
    FILE *file = fopen(path, "rb");
    if (!file) return RANK_IO;
    int status = RANK_INVALID;
    Work work;
    memset(&work, 0, sizeof work);
    double *chunk = NULL;
    unsigned char header[24];
    uint64_t n = 0, reserved = 0;

    if (fread(header, 1, sizeof header, file) != sizeof header) {
        status = ferror(file) ? RANK_IO : RANK_INVALID;
        goto done;
    }
    memcpy(&n, header + 8, 8);
    memcpy(&reserved, header + 16, 8);
    if (memcmp(header, "RANK01\0\0", 8) || !n || n > UINT32_MAX || reserved) goto done;

    status = work_init(&work, (size_t)n);
    if (status) goto done;
    {
        size_t cap = shard_rows < (size_t)n ? shard_rows : (size_t)n;
        if (cap > FILE_CHUNK_MAX) cap = FILE_CHUNK_MAX;
        chunk = malloc(cap * 24);
        if (!chunk) {
            status = RANK_MEMORY;
            goto done;
        }
        size_t remaining = (size_t)n;
        status = RANK_OK;
        while (remaining && !status) {
            size_t want = remaining < cap ? remaining : cap;
            if (fread(chunk, 24, want, file) != want) {
                status = ferror(file) ? RANK_IO : RANK_INVALID;
                break;
            }
            for (size_t i = 0; i < want; i++) {
                status = work_push(&work, chunk[3 * i], chunk[3 * i + 1], chunk[3 * i + 2]);
                if (status) break;
            }
            remaining -= want;
        }
        if (!status) {
            if (fgetc(file) != EOF) status = RANK_INVALID; /* trailing bytes */
            else if (ferror(file)) status = RANK_IO;
            else status = compute(&work, n, out);
        }
    }
done:
    free(chunk);
    work_free(&work);
    fclose(file);
    return status;
}
