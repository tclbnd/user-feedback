#include "core.h"

#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static double correlation(double xx, double yy, double xy) {
    if (!(xx > 0.0 && yy > 0.0)) return 0.0;
    return fmax(-1.0, fmin(1.0, (xy / sqrt(xx)) / sqrt(yy)));
}

typedef struct {
    double sum;
    double comp;
} Kahan;

static void kadd(Kahan *k, double value) {
    double adjusted = value - k->comp;
    double total = k->sum + adjusted;
    k->comp = (total - k->sum) - adjusted;
    k->sum = total;
}

static void *zalloc(size_t elements, size_t width) {
    if (elements != 0 && width > SIZE_MAX / elements) return NULL;
    return calloc(elements, width);
}

static void identity_order(uint32_t *idx, size_t n) {
    for (size_t i = 0; i < n; i++) idx[i] = (uint32_t)i;
}

/* Indirect stable LSD radix sorts. The keys array stays in original-row order
   and is never moved; idx (an array of row indices) is permuted so that
   keys[idx[i]] is ascending. scratch is a second index array of length n. An
   even number of passes leaves the result in idx. Stability keeps equal keys
   in incoming (original row) order, making the result independent of shard
   layout and of permutations inside equal-value blocks. */
static void radix_sort32_idx(const uint32_t *keys, uint32_t *idx,
                             uint32_t *scratch, size_t n) {
    enum { RADIX_BITS = 11, RADIX = 1 << RADIX_BITS, MASK = RADIX - 1 };
    size_t count[RADIX];
    uint32_t *src = idx, *dst = scratch;
    for (unsigned shift = 0; shift < 32; shift += RADIX_BITS) {
        memset(count, 0, sizeof(count));
        for (size_t i = 0; i < n; i++) count[(keys[src[i]] >> shift) & MASK]++;
        size_t running = 0;
        for (unsigned b = 0; b < RADIX; b++) {
            size_t c = count[b];
            count[b] = running;
            running += c;
        }
        for (size_t i = 0; i < n; i++) {
            uint32_t item = src[i];
            dst[count[(keys[item] >> shift) & MASK]++] = item;
        }
        uint32_t *swap = src;
        src = dst;
        dst = swap;
    }
}

static void radix_sort64_idx(const uint64_t *keys, uint32_t *idx,
                             uint32_t *scratch, size_t n) {
    enum { RADIX_BITS = 11, RADIX = 1 << RADIX_BITS, MASK = RADIX - 1 };
    size_t count[RADIX];
    uint32_t *src = idx, *dst = scratch;
    for (unsigned shift = 0; shift < 64; shift += RADIX_BITS) {
        memset(count, 0, sizeof(count));
        for (size_t i = 0; i < n; i++)
            count[(unsigned)((keys[src[i]] >> shift) & MASK)]++;
        size_t running = 0;
        for (unsigned b = 0; b < RADIX; b++) {
            size_t c = count[b];
            count[b] = running;
            running += c;
        }
        for (size_t i = 0; i < n; i++) {
            uint32_t item = src[i];
            unsigned digit = (unsigned)((keys[item] >> shift) & MASK);
            dst[count[digit]++] = item;
        }
        uint32_t *swap = src;
        src = dst;
        dst = swap;
    }
}

static uint64_t sort_key(double value) {
    uint64_t bits = 0;
    if (value != 0.0) memcpy(&bits, &value, sizeof(bits));
    const uint64_t sign = UINT64_C(1) << 63;
    return bits ^ (bits & sign ? UINT64_MAX : sign);
}

/* ---------- Fenwick tree over compressed y bins (1-based positions) ---------- */

static double bit_prefix(const double *tree, size_t positions) {
    double total = 0.0;
    for (size_t p = positions; p != 0; p &= p - 1) total += tree[p];
    return total;
}

static void bit_add(double *tree, size_t bins, size_t position, double weight) {
    for (size_t p = position; p <= bins; p += p & (0u - p)) tree[p] += weight;
}

int corr_report(const Span *spans, size_t shard_count, Report *out) {
    *out = (Report){0};

    /* First pass: validate and count the positive-weight population. */
    size_t n = 0;
    for (size_t s = 0; s < shard_count; s++) {
        Span a = spans[s];
        for (size_t i = 0; i < a.n; i++) {
            double ww = a.w[i], xx = a.x[i], yy = a.y[i];
            if (!isfinite(ww) || ww < 0.0 || !isfinite(xx) || !isfinite(yy))
                return CORR_INPUT;
            if (ww == 0.0) continue;
            if (n >= UINT32_MAX - 1 || n > SIZE_MAX / sizeof(double))
                return CORR_MEMORY;
            n++;
        }
    }
    if (n == 0) return CORR_INPUT;
    out->count = n;
    if (n == 1) return CORR_OK;

    int status = CORR_MEMORY;
    /* Data columns stay in compacted original-row order; every ordering is
       expressed through one index array, so values are never moved. Storage is
       repurposed in place to keep the working set small:
         vx: x values -> x sort keys -> weighted average x ranks
         vy: y values -> y sort keys -> weighted average y ranks
         vg: group ids (partial only) -> compressed y bins
         vw: weights (never overwritten)
       The 64-bit sort keys live in the vy/vx storage itself (never moved; the
       radix sort only permutes an index and reads keys through it). A single
       dedicated index scratch array backs every sort. Per-row working set at
       500k rows is ~20 MiB. */
    double *vx = zalloc(n, sizeof(*vx));
    double *vy = zalloc(n, sizeof(*vy));
    double *vw = zalloc(n, sizeof(*vw));
    uint32_t *vg = zalloc(n, sizeof(*vg));
    uint32_t *idx = zalloc(n, sizeof(*idx));
    uint32_t *scratch = zalloc(n, sizeof(*scratch));
    double *tree = NULL;
    if (!vx || !vy || !vw || !vg || !idx || !scratch)
        goto done;
    uint64_t *ykeys = (uint64_t *)(void *)vy; /* alias of vy, holds y sort keys */

    size_t row = 0;
    for (size_t s = 0; s < shard_count; s++) {
        Span a = spans[s];
        for (size_t i = 0; i < a.n; i++) {
            if (a.w[i] == 0.0) continue;
            vx[row] = a.x[i];
            vy[row] = a.y[i];
            vw[row] = a.w[i];
            vg[row] = a.group[i];
            row++;
        }
    }

    /* ===== 1. partial correlation, groups merged across every shard ===== */
    identity_order(idx, n);
    radix_sort32_idx(vg, idx, scratch, n);

    double pooled_xx = 0.0, pooled_yy = 0.0, pooled_xy = 0.0;
    for (size_t from = 0; from < n;) {
        size_t to = from + 1;
        uint32_t g = vg[idx[from]];
        while (to < n && vg[idx[to]] == g) to++;

        Kahan mass = {0}, sx = {0}, sy = {0};
        int const_x = 1, const_y = 1;
        double first_x = vx[idx[from]], first_y = vy[idx[from]];
        for (size_t k = from; k < to; k++) {
            size_t r = idx[k];
            kadd(&mass, vw[r]);
            kadd(&sx, vw[r] * vx[r]);
            kadd(&sy, vw[r] * vy[r]);
            if (k != from) {
                if (vx[r] != first_x) const_x = 0;
                if (vy[r] != first_y) const_y = 0;
            }
        }
        double mean_x = sx.sum / mass.sum;
        double mean_y = sy.sum / mass.sum;

        Kahan gxx = {0}, gyy = {0}, gxy = {0};
        for (size_t k = from; k < to; k++) {
            size_t r = idx[k];
            /* A column constant inside a group contributes exactly zero, even
               when groups use very different constant levels. */
            double dx = const_x ? 0.0 : vx[r] - mean_x;
            double dy = const_y ? 0.0 : vy[r] - mean_y;
            kadd(&gxx, vw[r] * dx * dx);
            kadd(&gyy, vw[r] * dy * dy);
            kadd(&gxy, vw[r] * dx * dy);
        }
        pooled_xx += gxx.sum;
        pooled_yy += gyy.sum;
        pooled_xy += gxy.sum;
        from = to;
    }
    out->partial = correlation(pooled_xx, pooled_yy, pooled_xy);

    /* ===== 2. weighted average ranks of y (keys indexed, ranks by original row) */
    for (size_t i = 0; i < n; i++) ykeys[i] = sort_key(vy[i]);
    identity_order(idx, n);
    radix_sort64_idx(ykeys, idx, scratch, n);

    size_t y_levels = 0;
    double weight_below = 0.0;
    for (size_t from = 0; from < n;) {
        size_t to = from + 1;
        uint64_t tied = ykeys[idx[from]];
        while (to < n && ykeys[idx[to]] == tied) to++;

        Kahan block_mass = {0};
        for (size_t k = from; k < to; k++) kadd(&block_mass, vw[idx[k]]);
        double rank = weight_below + block_mass.sum * 0.5;
        for (size_t k = from; k < to; k++) vy[idx[k]] = rank; /* vy now holds y ranks */
        for (size_t k = from; k < to; k++) vg[idx[k]] = (uint32_t)y_levels; /* y bin */
        weight_below += block_mass.sum;
        y_levels++;
        from = to;
    }

    /* ===== 3. weighted average ranks of x =====
       Reuse vy (which held y ranks) as the x order-preserving key array. The y
       ranks are reconstructed afterwards from the compressed y bins in vg and
       the weights, so no additional per-row key buffer is required. */
    uint64_t *xkeys = (uint64_t *)(void *)vy;
    for (size_t i = 0; i < n; i++) xkeys[i] = sort_key(vx[i]);
    identity_order(idx, n);
    radix_sort64_idx(xkeys, idx, scratch, n);

    size_t x_levels = 0;
    weight_below = 0.0;
    for (size_t from = 0; from < n;) {
        size_t to = from + 1;
        uint64_t tied = xkeys[idx[from]];
        while (to < n && xkeys[idx[to]] == tied) to++;

        Kahan block_mass = {0};
        for (size_t k = from; k < to; k++) kadd(&block_mass, vw[idx[k]]);
        double rank = weight_below + block_mass.sum * 0.5;
        for (size_t k = from; k < to; k++)
            vx[idx[k]] = rank; /* vx now holds the x rank for the block */
        weight_below += block_mass.sum;
        x_levels++;
        from = to;
    }

    /* Reconstruct weighted average y ranks in vy from the y bins (vg) and the
       weights: rank of a bin equals total weight in lower bins plus half its
       own weight. This exactly matches the ranks assigned during phase 2. */
    {
        double *bin_mass = zalloc(y_levels, sizeof(*bin_mass));
        double *bin_rank = zalloc(y_levels, sizeof(*bin_rank));
        if (!bin_mass || !bin_rank) {
            free(bin_mass);
            free(bin_rank);
            goto done;
        }
        for (size_t i = 0; i < n; i++) bin_mass[vg[i]] += vw[i];
        double accum = 0.0;
        for (size_t b = 0; b < y_levels; b++) {
            bin_rank[b] = accum + bin_mass[b] * 0.5;
            accum += bin_mass[b];
        }
        for (size_t i = 0; i < n; i++) vy[i] = bin_rank[vg[i]];
        free(bin_rank);
        free(bin_mass);
    }

    /* ===== Spearman: weighted Pearson correlation of the two rank columns ===== */
    if (x_levels == 1 || y_levels == 1) {
        out->spearman = 0.0;
    } else {
        Kahan mass = {0}, srx = {0}, sry = {0};
        for (size_t k = 0; k < n; k++) {
            kadd(&mass, vw[k]);
            kadd(&srx, vw[k] * vx[k]);
            kadd(&sry, vw[k] * vy[k]);
        }
        double mean_rx = srx.sum / mass.sum;
        double mean_ry = sry.sum / mass.sum;
        Kahan rxx = {0}, ryy = {0}, rxy = {0};
        for (size_t k = 0; k < n; k++) {
            double dx = vx[k] - mean_rx;
            double dy = vy[k] - mean_ry;
            kadd(&rxx, vw[k] * dx * dx);
            kadd(&ryy, vw[k] * dy * dy);
            kadd(&rxy, vw[k] * dx * dy);
        }
        out->spearman = correlation(rxx.sum, ryy.sum, rxy.sum);
    }

    /* Spearman is done. idx still enumerates rows in x-ascending order, and
       equal x values share one weighted average rank in vx, so x-tie blocks are
       detectable directly from vx. The radix index scratch is no longer needed.
       (xkeys aliases vy and must not be freed separately.) */
    free(scratch);
    scratch = NULL;

    tree = zalloc(y_levels + 1, sizeof(*tree));
    if (!tree) goto done;

    double concordant = 0.0, discordant = 0.0, seen_mass = 0.0;
    for (size_t from = 0; from < n;) {
        size_t to = from + 1;
        double tied_rank = vx[idx[from]];
        while (to < n && vx[idx[to]] == tied_rank) to++;

        /* Query the whole x-tie block before inserting any member, so pairs
           sharing an x value never contribute in either direction. */
        for (size_t k = from; k < to; k++) {
            size_t r = idx[k];
            size_t bin = (size_t)vg[r];
            double lower = bit_prefix(tree, bin);        /* strictly smaller y */
            double at_or_below = bit_prefix(tree, bin + 1);
            double higher = seen_mass - at_or_below;     /* strictly larger y */
            concordant += vw[r] * lower;
            discordant += vw[r] * higher;
        }
        for (size_t k = from; k < to; k++) {
            size_t r = idx[k];
            bit_add(tree, y_levels, (size_t)vg[r] + 1, vw[r]);
            seen_mass += vw[r];
        }
        from = to;
    }
    free(tree);
    tree = NULL;
    double comparable = concordant + discordant;
    out->concordance = comparable > 0.0 ? concordant / comparable : 0.0;

    status = CORR_OK;

done:
    free(tree);
    free(scratch);
    free(idx);
    free(vg);
    free(vw);
    free(vy);
    free(vx);
    return status;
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
