#include "rankcorr.h"

#include <fcntl.h>
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

/* ------------------------------------------------------------------------- */
/* Small building blocks                                                     */
/* ------------------------------------------------------------------------- */

/* Normalize a signed zero to +0.0; every other value is untouched. */
static inline double norm_zero(double v)
{
    return v == 0.0 ? 0.0 : v;
}

/* Neumaier compensated summation. */
typedef struct {
    double sum;
    double comp;
} Acc;

static inline void acc_init(Acc *a)
{
    a->sum = 0.0;
    a->comp = 0.0;
}

static inline void acc_add(Acc *a, double v)
{
    double t = a->sum + v;
    if (fabs(a->sum) >= fabs(v))
        a->comp += (a->sum - t) + v;
    else
        a->comp += (v - t) + a->sum;
    a->sum = t;
}

static inline double acc_value(const Acc *a)
{
    return a->sum + a->comp;
}

/* ------------------------------------------------------------------------- */
/* Compact observation record (unique (x, y) point with merged weight)       */
/* ------------------------------------------------------------------------- */

typedef struct {
    double x, y;
    double w;
} Pt;

static int cmp_xy(const void *pa, const void *pb)
{
    const Pt *a = (const Pt *)pa;
    const Pt *b = (const Pt *)pb;
    if (a->x < b->x) return -1;
    if (a->x > b->x) return 1;
    if (a->y < b->y) return -1;
    if (a->y > b->y) return 1;
    return 0;
}

/* qsort has no context argument, so the y-order comparator uses file scope. */
static const Pt *g_pts;

static int cmp_yidx(const void *pa, const void *pb)
{
    size_t i = *(const size_t *)pa;
    size_t j = *(const size_t *)pb;
    if (g_pts[i].y < g_pts[j].y) return -1;
    if (g_pts[i].y > g_pts[j].y) return 1;
    if (g_pts[i].x < g_pts[j].x) return -1;
    if (g_pts[i].x > g_pts[j].x) return 1;
    return i < j ? -1 : (i > j ? 1 : 0);
}

/* ------------------------------------------------------------------------- */
/* Fenwick tree over normalized probability mass                             */
/* ------------------------------------------------------------------------- */

typedef struct {
    double *tree; /* length n + 1, 1-based; slot 0 unused */
    size_t n;
} Fenwick;

static inline size_t fenwick_next(size_t k)
{
    return k + (k & (size_t)0 - k);
}

static void fenwick_add(Fenwick *fw, size_t i, double v)
{
    for (size_t k = i + 1; k <= fw->n; k = fenwick_next(k))
        fw->tree[k] += v;
}

/* Half-open prefix: sum of slots [0, i).  i == 0 returns 0. */
static double fenwick_prefix(const Fenwick *fw, size_t i)
{
    double s = 0.0;
    for (size_t k = i; k > 0; k &= k - 1)
        s += fw->tree[k];
    return s;
}

/* ------------------------------------------------------------------------- */
/* Merge identical (x, y) records.  Signed zeros must be normalized first.  */
/* Returns the number of unique points; weights are summed with compensation*/
/* so atom-splitting / record reordering cannot change the merged mass.      */
/* ------------------------------------------------------------------------- */

static size_t merge_points(Pt *pts, size_t m)
{
    qsort(pts, m, sizeof(Pt), cmp_xy);
    size_t u = 0;
    for (size_t i = 0; i < m;) {
        size_t j = i + 1;
        Acc gacc;
        acc_init(&gacc);
        acc_add(&gacc, pts[i].w);
        while (j < m && cmp_xy(&pts[j], &pts[i]) == 0) {
            acc_add(&gacc, pts[j].w);
            j++;
        }
        pts[u].x = pts[i].x;
        pts[u].y = pts[i].y;
        pts[u].w = acc_value(&gacc);
        u++;
        i = j;
    }
    return u;
}

/* ------------------------------------------------------------------------- */
/* Core statistics over the compacted unique points (weights still raw).     */
/* ------------------------------------------------------------------------- */

static int compute(Pt *pts, size_t m, uint64_t n_in, uint64_t positive,
                   RankCorrResult *out)
{
    int rc = RANKCORR_OK;
    size_t *order = NULL, *ygrp = NULL;
    double *cx = NULL, *cy = NULL, *p = NULL;
    double *ftree = NULL;

    /* Exact binary exponent rescaling around the largest mass: keeps every
       product/ratio inside finite binary64 range even when weights span
       hundreds of magnitudes.  Only exponents move, no rounding occurs. */
    int k_exp = ilogb(pts[0].w);
    for (size_t i = 1; i < m; i++) {
        int e = ilogb(pts[i].w);
        if (e > k_exp)
            k_exp = e;
    }
    Acc wacc;
    acc_init(&wacc);
    for (size_t i = 0; i < m; i++) {
        pts[i].w = scalbn(pts[i].w, -k_exp);
        if (!(pts[i].w > 0.0) || !isfinite(pts[i].w))
            return RANKCORR_INVALID;
        acc_add(&wacc, pts[i].w);
    }
    double wscaled = acc_value(&wacc);
    double W = scalbn(wscaled, k_exp);
    if (!isfinite(W) || !(W > 0.0))
        return RANKCORR_INVALID; /* effective weight overflowed binary64 */

    p = (double *)malloc(m * sizeof(double));
    order = (size_t *)malloc(m * sizeof(size_t));
    ygrp = (size_t *)malloc(m * sizeof(size_t));
    cx = (double *)malloc(m * sizeof(double));
    cy = (double *)malloc(m * sizeof(double));
    if (!p || !order || !ygrp || !cx || !cy) {
        rc = RANKCORR_IO;
        goto done;
    }
    for (size_t i = 0; i < m; i++) {
        p[i] = pts[i].w / wscaled; /* normalized mass; rescale cancels */
        order[i] = i;
    }

    /* ---- y-rank permutation ----------------------------------------- */
    g_pts = pts;
    qsort(order, m, sizeof(size_t), cmp_yidx);

    /* ---- Y marginal groups: mid-ranks, b_l, tie correction, s ------- */
    double tcy = 0.0;
    size_t s = 0;
    {
        Acc cum;
        acc_init(&cum);
        size_t i = 0;
        while (i < m) {
            size_t j = i;
            Acc bacc;
            acc_init(&bacc);
            while (j < m && pts[order[j]].y == pts[order[i]].y) {
                acc_add(&bacc, p[order[j]]);
                j++;
            }
            double before = acc_value(&cum);
            double b = acc_value(&bacc);
            double c = before + 0.5 * b - 0.5; /* R_y - 1/2 */
            for (size_t t = i; t < j; t++) {
                cy[order[t]] = c;
                ygrp[order[t]] = s; /* distinct-y group id, 0..s-1 */
            }
            /* 1 - sum b^3 = sum b(1-b)(1+b); single group -> exactly 0.0,
               built from non-negative terms to avoid 1 - sum(...) cancel */
            tcy += b * (1.0 - b) * (1.0 + b);
            acc_add(&cum, b);
            s++;
            i = j;
        }
    }

    /* ---- X marginal groups (points stay xy-sorted) ------------------ */
    double tcx = 0.0;
    double dx = 0.0; /* unordered tie-free mass (Somers denominator) */
    size_t r = 0;
    {
        Acc cum;
        acc_init(&cum);
        size_t i = 0;
        while (i < m) {
            size_t j = i;
            Acc aacc;
            acc_init(&aacc);
            while (j < m && pts[j].x == pts[i].x) {
                acc_add(&aacc, p[j]);
                j++;
            }
            double before = acc_value(&cum);
            double a = acc_value(&aacc);
            double c = before + 0.5 * a - 0.5; /* R_x - 1/2 */
            for (size_t t = i; t < j; t++)
                cx[t] = c;
            tcx += a * (1.0 - a) * (1.0 + a); /* 1 - sum a^3 */
            /* Somers denominator in the same one-direction (unordered-pair)
               convention as the Fenwick P/Q sweeps: 1/2 sum_k a_k(1-a_k),
               equal to (1 - sum a_k^2)/2; sum of non-negative terms */
            dx += 0.5 * a * (1.0 - a);
            acc_add(&cum, a);
            r++;
            i = j;
        }
    }

    /* ---- weighted covariance of centered mid-ranks ------------------ */
    Acc covacc;
    acc_init(&covacc);
    for (size_t i = 0; i < m; i++)
        acc_add(&covacc, p[i] * cx[i] * cy[i]);
    double cov = acc_value(&covacc);

    /* Var_w(R_x)=tcx/12, Var_w(R_y)=tcy/12 -> rho = 12 cov / sqrt(tcx tcy) */
    int has_rho = (r >= 2 && s >= 2 && tcx > 0.0 && tcy > 0.0);
    double rho = 0.0;
    if (has_rho) {
        rho = 12.0 * cov / sqrt(tcx * tcy);
        if (rho > 1.0) rho = 1.0;
        else if (rho < -1.0) rho = -1.0;
    }

    /* ---- Somers' D(Y|X): Fenwick sweeps over x-groups --------------- */
    int has_sd = (r >= 2 && dx > 0.0);
    double somers = 0.0;
    if (has_sd) {
        if (s == 1) {
            somers = 0.0; /* X varies, Y constant: P = Q = 0 */
        } else {
            ftree = (double *)calloc(s + 1, sizeof(double));
            if (!ftree) {
                rc = RANKCORR_IO;
                goto done;
            }
            Acc pacc, qacc;
            acc_init(&pacc);
            acc_init(&qacc);
            Fenwick fw;
            fw.tree = ftree;
            fw.n = s;

            /* Pass A: concordant mass.  Tree slot equals the ascending
               y-group id.  Every point queries the strict prefix of its
               own y-group; the whole x-group is published only after all
               of its queries, so any pair sharing an x value is excluded. */
            size_t gi = 0;
            while (gi < m) {
                size_t gj = gi;
                while (gj < m && pts[gj].x == pts[gi].x)
                    gj++;
                for (size_t t = gi; t < gj; t++) {
                    double lower = fenwick_prefix(&fw, ygrp[t]);
                    acc_add(&pacc, p[t] * lower);
                }
                for (size_t t = gi; t < gj; t++)
                    fenwick_add(&fw, ygrp[t], p[t]);
                gi = gj;
            }

            /* Pass B: discordant mass.  Identical sweep over reversed
               y-group slots, so the strict prefix holds earlier mass with
               a strictly larger y. */
            memset(ftree, 0, (s + 1) * sizeof(double));
            gi = 0;
            while (gi < m) {
                size_t gj = gi;
                while (gj < m && pts[gj].x == pts[gi].x)
                    gj++;
                for (size_t t = gi; t < gj; t++) {
                    size_t rev = s - 1 - ygrp[t];
                    double upper = fenwick_prefix(&fw, rev);
                    acc_add(&qacc, p[t] * upper);
                }
                for (size_t t = gi; t < gj; t++)
                    fenwick_add(&fw, s - 1 - ygrp[t], p[t]);
                gi = gj;
            }

            /* Both sweeps count each cross-x pair once from its earlier-x
               endpoint; dx = 1/2 sum a_k(1-a_k) is the matching unordered
               tie-free mass, so the ratio equals the ordered-pair measure
               (P - Q) / (1 - sum a_k^2) with every factor of 2 cancelled. */
            double P = acc_value(&pacc);
            double Q = acc_value(&qacc);
            somers = (P - Q) / dx;
            if (somers > 1.0) somers = 1.0;
            else if (somers < -1.0) somers = -1.0;
        }
    }

    out->n = n_in;
    out->positive = positive;
    out->unique_pairs = (uint64_t)m;
    out->effective_weight = W;
    out->rho = rho;
    out->somers_d = somers;
    out->tie_correction_x = tcx;
    out->tie_correction_y = tcy;
    out->has_rho = has_rho ? 1 : 0;
    out->has_somers_d = has_sd ? 1 : 0;

done:
    free(ftree);
    free(cy);
    free(cx);
    free(ygrp);
    free(order);
    free(p);
    return rc;
}

/* ------------------------------------------------------------------------- */
/* Flat array entry point                                                    */
/* ------------------------------------------------------------------------- */

int rankcorr_flat(const double *flat, size_t n, size_t shard_rows,
                  RankCorrResult *out)
{
    (void)shard_rows;
    if (!flat || !out || n == 0 || n > SIZE_MAX / 3u)
        return RANKCORR_INVALID;

    Pt *pts = (Pt *)malloc(n * sizeof(Pt));
    if (!pts)
        return RANKCORR_IO;

    size_t m = 0;
    uint64_t positive = 0;
    for (size_t i = 0; i < n; i++) {
        double x = flat[3 * i];
        double y = flat[3 * i + 1];
        double w = flat[3 * i + 2];
        /* zero-weight rows must still carry finite, non-negative coords */
        if (!isfinite(x) || !isfinite(y) || !isfinite(w) || w < 0.0) {
            free(pts);
            return RANKCORR_INVALID;
        }
        x = norm_zero(x);
        y = norm_zero(y);
        w = norm_zero(w);
        if (w == 0.0)
            continue;
        pts[m].x = x;
        pts[m].y = y;
        pts[m].w = w;
        m++;
        positive++;
    }

    if (m == 0) {
        free(pts);
        return RANKCORR_INVALID;
    }

    size_t u = merge_points(pts, m);
    int rc = compute(pts, u, (uint64_t)n, positive, out);
    free(pts);
    return rc;
}

/* ------------------------------------------------------------------------- */
/* mmap file entry point (zero-copy reads, shard-wise validation)            */
/* ------------------------------------------------------------------------- */

#define RC_HEADER_SIZE 24u
#define RC_RECORD_SIZE 24u
#define RC_MAGIC "RKCR01\0\0"
#define RC_MAX_COUNT (1ULL << 53)

int rankcorr_file(const char *path, size_t shard_rows, RankCorrResult *out)
{
    (void)shard_rows;
    if (!path || !out)
        return RANKCORR_INVALID;

    int fd = open(path, O_RDONLY);
    if (fd < 0)
        return RANKCORR_IO;

    struct stat st;
    if (fstat(fd, &st) != 0 || st.st_size < 0) {
        close(fd);
        return RANKCORR_IO;
    }
    uint64_t fsize = (uint64_t)st.st_size;
    if (fsize < RC_HEADER_SIZE ||
        (fsize - RC_HEADER_SIZE) % RC_RECORD_SIZE != 0) {
        close(fd);
        return RANKCORR_INVALID;
    }
    uint64_t n64 = (fsize - RC_HEADER_SIZE) / RC_RECORD_SIZE;
    if (n64 == 0 || n64 > SIZE_MAX / sizeof(Pt)) {
        close(fd);
        return RANKCORR_INVALID;
    }
    size_t n = (size_t)n64;

    unsigned char *map = (unsigned char *)mmap(NULL, (size_t)fsize,
                                               PROT_READ, MAP_PRIVATE, fd, 0);
    close(fd);
    if (map == MAP_FAILED)
        return RANKCORR_IO;

    int rc = RANKCORR_OK;
    if (memcmp(map, RC_MAGIC, 8) != 0) {
        rc = RANKCORR_INVALID;
        goto unmap;
    }
    uint64_t hdr_n, layout;
    memcpy(&hdr_n, map + 8, 8);
    memcpy(&layout, map + 16, 8);
    if (hdr_n != n64 || (layout != 0 && layout != 1)) {
        rc = RANKCORR_INVALID;
        goto unmap;
    }

    Pt *pts = (Pt *)malloc(n * sizeof(Pt));
    if (!pts) {
        rc = RANKCORR_IO;
        goto unmap;
    }

    size_t m = 0;
    uint64_t positive = 0;
    const unsigned char *base = map + RC_HEADER_SIZE;

    for (size_t i = 0; i < n; i++) {
        const unsigned char *rec = base + i * RC_RECORD_SIZE;
        double x, y, w;
        memcpy(&x, rec, 8);
        memcpy(&y, rec + 8, 8);
        if (layout == 0) {
            memcpy(&w, rec + 16, 8);
        } else {
            uint64_t cnt;
            memcpy(&cnt, rec + 16, 8);
            if (cnt > RC_MAX_COUNT) {
                free(pts);
                rc = RANKCORR_INVALID;
                goto unmap;
            }
            w = (double)cnt; /* exact for all cnt <= 2^53 */
        }
        if (!isfinite(x) || !isfinite(y) || !isfinite(w) || w < 0.0) {
            free(pts);
            rc = RANKCORR_INVALID;
            goto unmap;
        }
        x = norm_zero(x);
        y = norm_zero(y);
        w = norm_zero(w);
        if (w == 0.0)
            continue;
        pts[m].x = x;
        pts[m].y = y;
        pts[m].w = w;
        m++;
        positive++;
    }

    if (m == 0) {
        free(pts);
        rc = RANKCORR_INVALID;
        goto unmap;
    }

    size_t u = merge_points(pts, m);
    rc = compute(pts, u, n64, positive, out);
    free(pts);

unmap:
    munmap(map, (size_t)fsize);
    return rc;
}

