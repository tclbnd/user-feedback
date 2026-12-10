#include "ktau.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { double x, y, w; } P;

/* Kahan compensated summation */
typedef struct { double s, c; } KSum;

static void kadd(KSum *k, double v) {
    double y = v - k->c;
    double t = k->s + y;
    k->c = (t - k->s) - y;
    k->s = t;
}

static int cmp_xyw(const void *a, const void *b) {
    const P *pa = (const P *)a, *pb = (const P *)b;
    if (pa->x < pb->x) return -1;
    if (pa->x > pb->x) return 1;
    if (pa->y < pb->y) return -1;
    if (pa->y > pb->y) return 1;
    if (pa->w < pb->w) return -1;
    if (pa->w > pb->w) return 1;
    return 0;
}

static int cmp_d(const void *a, const void *b) {
    double da = *(const double *)a, db = *(const double *)b;
    if (da < db) return -1;
    if (da > db) return 1;
    return 0;
}

/* Fenwick tree over doubles; external indices are 0-based. */
static double bit_prefix(const double *t, size_t k) { /* sum of first k cells */
    double s = 0.0;
    while (k > 0) {
        s += t[k - 1];
        k -= k & ((size_t)0 - k);
    }
    return s;
}

static void bit_add(double *t, size_t n, size_t i, double v) {
    for (i++; i <= n; i += i & ((size_t)0 - i)) t[i - 1] += v;
}

static size_t y_rank(const double *ys, size_t ny, double y) {
    size_t lo = 0, hi = ny;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        if (ys[mid] < y) lo = mid + 1;
        else hi = mid;
    }
    return lo;
}

static double clamp01(double v) {
    if (v < 0.0) return 0.0;
    if (v > 1.0) return 1.0;
    return v;
}

static double clamp11(double v) {
    if (v < -1.0) return -1.0;
    if (v > 1.0) return 1.0;
    return v;
}

/*
 * Core computation over m positive-weight points p (modified in place).
 * Weights are normalised to u_k with sum ~ 1 so every share stays in [0, 1]
 * regardless of the original weight magnitude (no overflow/underflow).
 */
static int core(P *p, size_t m, uint64_t n_total, uint64_t positive, KtauResult *out) {
    /* Canonical total order by (x, y, w): the sorted array is a pure function
     * of the input multiset, so every downstream summation is bit-exact
     * regardless of input record order. -0.0 and +0.0 compare equal. */
    qsort(p, m, sizeof(P), cmp_xyw);

    /* normalise weights to u_k with sum ~ 1 so every share stays in [0, 1]
     * regardless of the original weight magnitude (no overflow/underflow) */
    double wmax = 0.0;
    for (size_t i = 0; i < m; i++) if (p[i].w > wmax) wmax = p[i].w;
    KSum s = {0.0, 0.0};
    for (size_t i = 0; i < m; i++) kadd(&s, p[i].w / wmax);
    for (size_t i = 0; i < m; i++) p[i].w = (p[i].w / wmax) / s.s;

    /* merge identical coordinates into atomic points (weights arrive in
     * ascending order inside each run thanks to the sort key) */
    size_t u = 0;
    for (size_t i = 0; i < m; ) {
        size_t j = i + 1;
        KSum w = {p[i].w, 0.0};
        while (j < m && p[j].x == p[i].x && p[j].y == p[i].y) kadd(&w, p[j++].w);
        p[u] = p[i];
        p[u].w = w.s;
        u++;
        i = j;
    }
    m = u;

    /* x-group scan: distinct-x count, 1 - T_x = 2 * sum_{a<b} U_a U_b, and the
     * within-x-group distinct-y pair weight; all accumulated directly in
     * positive cross terms to avoid cancellation near degeneracy */
    KSum dxk = {0.0, 0.0}, run = {0.0, 0.0}, wy = {0.0, 0.0};
    size_t nx = 0;
    for (size_t i = 0; i < m; ) {
        size_t j = i + 1;
        double U = p[i].w;
        while (j < m && p[j].x == p[i].x) U += p[j++].w;
        kadd(&dxk, U * run.s);
        kadd(&run, U);
        double rg = 0.0; /* points inside one x-group always have distinct y */
        for (size_t k = i; k < j; k++) {
            kadd(&wy, p[k].w * rg);
            rg += p[k].w;
        }
        nx++;
        i = j;
    }

    /* distinct y values for rank compression */
    double *ys = (double *)malloc(m * sizeof(double));
    if (!ys) return KTAU_IO;
    for (size_t i = 0; i < m; i++) ys[i] = p[i].y;
    qsort(ys, m, sizeof(double), cmp_d);
    size_t ny = 0;
    for (size_t i = 0; i < m; i++) {
        if (ny == 0 || ys[i] != ys[ny - 1]) ys[ny++] = ys[i];
    }

    double *bit = (double *)calloc(ny, sizeof(double));
    if (!bit) { free(ys); return KTAU_IO; }

    /*
     * Sweep x-groups in increasing x. Points of the current group query the
     * tree (holding only strictly smaller x) before being inserted, so
     * same-x pairs never contribute to concordant/discordant/tie-y counts.
     */
    KSum c = {0.0, 0.0}, d = {0.0, 0.0};
    for (size_t i = 0; i < m; ) {
        size_t j = i + 1;
        while (j < m && p[j].x == p[i].x) j++;
        double tot = bit_prefix(bit, ny);
        for (size_t k = i; k < j; k++) {
            size_t r = y_rank(ys, ny, p[k].y);
            double le = bit_prefix(bit, r + 1); /* weight with y' <= y */
            double lt = bit_prefix(bit, r);     /* weight with y' <  y */
            double w = p[k].w;
            kadd(&c, w * lt);
            kadd(&d, w * (tot - le));
        }
        for (size_t k = i; k < j; k++) bit_add(bit, ny, y_rank(ys, ny, p[k].y), p[k].w);
        i = j;
    }
    free(ys);
    free(bit);

    double cs = clamp01(2.0 * c.s);
    double ds = clamp01(2.0 * d.s);
    /* 1 - T_x and 1 - T_y as sums of positive cross-pair terms (no cancellation):
     * distinct-x pairs, resp. distinct-y pairs (cross-x concordant + discordant
     * plus within-x-group pairs, whose y values are always distinct) */
    double dx = 2.0 * dxk.s;
    double dy = 2.0 * (c.s + d.s + wy.s);
    double diff = 2.0 * (c.s - d.s);

    uint32_t fl = 0;
    double tau_b = 0.0, somers = 0.0;
    if (nx >= 2) {
        fl |= KTAU_SOMERS_D;
        somers = dx > 0.0 ? clamp11(diff / dx) : 0.0;
        if (ny >= 2) {
            fl |= KTAU_TAU_B;
            tau_b = (dx > 0.0 && dy > 0.0) ? clamp11(diff / (sqrt(dx) * sqrt(dy))) : 0.0;
        }
    }

    out->n = n_total;
    out->positive = positive;
    out->unique_pairs = (uint64_t)m;
    out->flags = fl;
    out->tau_b = tau_b;
    out->somers_d = somers;
    out->concordant_share = cs;
    out->discordant_share = ds;
    return KTAU_OK;
}

int ktau_flat(const double *flat, size_t n, size_t shard_rows, KtauResult *out) {
    (void)shard_rows; /* in-memory one-shot; sharding only affects file IO */
    if (!flat || !out || n == 0 || n > SIZE_MAX / sizeof(P)) return KTAU_INVALID;
    P *p = (P *)malloc(n * sizeof(P));
    if (!p) return KTAU_IO;
    size_t m = 0;
    for (size_t i = 0; i < n; i++) {
        double x = flat[3 * i], y = flat[3 * i + 1], w = flat[3 * i + 2];
        if (!isfinite(x) || !isfinite(y) || !isfinite(w) || w < 0.0) {
            free(p);
            return KTAU_INVALID;
        }
        if (w > 0.0) p[m++] = (P){x, y, w};
    }
    if (m == 0) { free(p); return KTAU_INVALID; }
    int rc = core(p, m, (uint64_t)n, (uint64_t)m, out);
    free(p);
    return rc;
}

#define KTAU_MAX_SHARD 65536u
#define KTAU_MAX_COUNT ((uint64_t)1 << 53)

int ktau_file(const char *path, size_t shard_rows, KtauResult *out) {
    if (!path || !out) return KTAU_INVALID;
    FILE *f = fopen(path, "rb");
    if (!f) return KTAU_IO;
    int rc = KTAU_INVALID;
    unsigned char h[24];
    uint64_t n = 0, layout = 0, positive = 0;
    P *pts = NULL;
    unsigned char *buf = NULL;
    size_t m = 0, cap = 0;

    if (fread(h, 1, 24, f) != 24 || memcmp(h, "KTAU01\0\0", 8) != 0) goto done;
    memcpy(&n, h + 8, 8);
    memcpy(&layout, h + 16, 8);
    if (n < 1 || layout > 1 || n > (uint64_t)(SIZE_MAX - 24u) / 24u) goto done;
    {
        long end;
        if (fseek(f, 0, SEEK_END) != 0) { rc = KTAU_IO; goto done; }
        end = ftell(f);
        if (end < 0) { rc = KTAU_IO; goto done; }
        if ((uint64_t)end != 24u + 24u * n) goto done; /* truncated or trailing bytes */
        if (fseek(f, 24, SEEK_SET) != 0) { rc = KTAU_IO; goto done; }
    }
    {
        size_t shard = shard_rows ? shard_rows : 1;
        uint64_t left = n;
        if (shard > KTAU_MAX_SHARD) shard = KTAU_MAX_SHARD;
        if ((uint64_t)shard > n) shard = (size_t)n;
        buf = (unsigned char *)malloc(shard * 24u);
        if (!buf) { rc = KTAU_IO; goto done; }
        while (left > 0) {
            size_t chunk = left < (uint64_t)shard ? (size_t)left : shard;
            if (fread(buf, 24, chunk, f) != chunk) { rc = KTAU_IO; goto done; }
            for (size_t k = 0; k < chunk; k++) {
                const unsigned char *rec = buf + 24u * k;
                double x, y, w;
                memcpy(&x, rec, 8);
                memcpy(&y, rec + 8, 8);
                if (layout == 1) {
                    uint64_t cw;
                    memcpy(&cw, rec + 16, 8);
                    if (cw > KTAU_MAX_COUNT) goto done;
                    w = (double)cw;
                } else {
                    memcpy(&w, rec + 16, 8);
                }
                if (!isfinite(x) || !isfinite(y) || !isfinite(w) || w < 0.0) goto done;
                if (w > 0.0) {
                    if (m == cap) {
                        size_t ncap;
                        P *np;
                        if (cap > SIZE_MAX / (2u * sizeof(P))) goto done;
                        ncap = cap ? cap * 2u : 1024u;
                        np = (P *)realloc(pts, ncap * sizeof(P));
                        if (!np) { rc = KTAU_IO; goto done; }
                        pts = np;
                        cap = ncap;
                    }
                    pts[m++] = (P){x, y, w};
                }
            }
            left -= chunk;
        }
    }
    positive = (uint64_t)m;
    if (m == 0) goto done; /* no positive-weight row */
    rc = core(pts, m, n, positive, out);

done:
    free(pts);
    free(buf);
    fclose(f);
    return rc;
}
