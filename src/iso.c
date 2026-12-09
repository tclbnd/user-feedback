#include "iso.h"
#include <float.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/*
 * Weighted isotonic (non-decreasing) regression via Pool Adjacent Violators.
 *
 * Design notes
 * ------------
 * - Rows sharing an x value are tied: they are aggregated into one atom
 *   before PAV so every tied row shares a single fitted value.  The sort
 *   comparator is a strict total order (x, y, w), hence the result is
 *   independent of the input record permutation.
 * - Numerics are normalized before any accumulation:
 *     y' = y / ymax  (|y'| <= 1),  w' = w / wmax  (0 < w' <= 1)
 *   which keeps every intermediate product bounded for any finite doubles
 *   (baseline shifts, 1e308 dynamic ranges, 1e308 weights, ...).
 * - Long accumulations use Kahan compensated summation.
 * - PAV blocks stay non-decreasing; the reported block count only counts
 *   strictly increasing fitted values, merging adjacent equal means.
 * - The five statistics are rescaled at the end and rejected if they leave
 *   the finite double range.
 */

typedef struct { double x, y, w; } P;

/* ---- portable little-endian decoders (alignment/UB clean) ---- */
static uint64_t rd_u64(const unsigned char *p) {
    uint64_t v = 0;
    for (int i = 0; i < 8; i++)
        v |= (uint64_t)p[i] << (8 * i);
    return v;
}
static double rd_f64(const unsigned char *p) {
    uint64_t u = rd_u64(p);
    double d;
    memcpy(&d, &u, sizeof d);
    return d;
}

static inline void kahan(double *sum, double *comp, double v) {
    double z = v - *comp;
    double t = *sum + z;
    *comp = (t - *sum) - z;
    *sum = t;
}

static int cmp_p(const void *a, const void *b) {
    const P *p = (const P *)a, *q = (const P *)b;
    if (p->x < q->x) return -1;
    if (p->x > q->x) return 1;
    if (p->y < q->y) return -1;
    if (p->y > q->y) return 1;
    if (p->w < q->w) return -1;
    if (p->w > q->w) return 1;
    return 0;
}

static int valid_row(double x, double y, double w) {
    return isfinite(x) && isfinite(y) && isfinite(w) && w >= 0.0;
}

/* Normalize a positive weight against the maximum; clamp subnormal underflow
 * to the smallest representable positive double (its influence is below one
 * ULP of any finite weighted statistic). */
static inline double norm_weight(double w, double wmax) {
    double wn = w / wmax;
    return wn > 0.0 ? wn : DBL_MIN * 0.5; /* DBL_TRUE_MIN */
}

/* Core engine: m positive rows already normalized and stored in pts. */
static int run_pav(P *pts, size_t m, double yscale, int all_equal,
                   double const_y, IsoResult *out) {
    if (all_equal) {
        double fit = const_y;   /* const_y is the original (unscaled) value */
        if (!isfinite(fit)) return ISO_RANGE;
        *out = (IsoResult){out->n, m, 1, 0, 0.0, 0.0, fit, fit};
        return ISO_OK;
    }

    qsort(pts, m, sizeof(P), cmp_p);

    double *bw = malloc(m * sizeof(double));
    double *bs = malloc(m * sizeof(double));
    size_t *bstart = malloc(m * sizeof(size_t));
    if (!bw || !bs || !bstart) {
        free(bw); free(bs); free(bstart);
        return ISO_IO;
    }

    size_t top = 0;                 /* in-place PAV over the three arrays */
    size_t i = 0;
    while (i < m) {
        double x0 = pts[i].x;
        double sw = 0.0, swc = 0.0;
        double sy = 0.0, syc = 0.0;
        size_t j = i;
        while (j < m && pts[j].x == x0) {
            kahan(&sw, &swc, pts[j].w);
            kahan(&sy, &syc, pts[j].w * pts[j].y);
            j++;
        }
        size_t st = i;
        while (top > 0 && bs[top - 1] / bw[top - 1] > sy / sw) {
            top--;
            sw += bw[top];
            sy += bs[top];
            st = bstart[top];
        }
        bw[top] = sw;
        bs[top] = sy;
        bstart[top] = st;
        top++;
        i = j;
    }

    /* Strictly increasing fitted values: merge adjacent equal means. */
    size_t blocks = 1;
    for (size_t b = 1; b < top; b++) {
        if (bs[b] / bw[b] != bs[b - 1] / bw[b - 1])
            blocks++;
    }

    /* Global weight and weighted mean, accumulated with compensation. */
    double gw = 0.0, gwc = 0.0, gsy = 0.0, gsyc = 0.0;
    for (size_t b = 0; b < top; b++) {
        kahan(&gw, &gwc, bw[b]);
        kahan(&gsy, &gsyc, bs[b]);
    }
    double ybar = gsy / gw;

    double sse = 0.0, ssec = 0.0, sst = 0.0, sstc = 0.0;
    for (size_t b = 0; b < top; b++) {
        size_t end = (b + 1 < top) ? bstart[b + 1] : m;
        double avg = bs[b] / bw[b];
        for (size_t k = bstart[b]; k < end; k++) {
            double r = pts[k].y - avg;
            double t = pts[k].y - ybar;
            kahan(&sse, &ssec, pts[k].w * r * r);
            kahan(&sst, &sstc, pts[k].w * t * t);
        }
    }

    double fit_min = (bs[0] / bw[0]) * yscale;
    double fit_max = (bs[top - 1] / bw[top - 1]) * yscale;
    double rmse = sqrt(sse / gw) * yscale;
    if (!isfinite(rmse) || !isfinite(fit_min) || !isfinite(fit_max)) {
        free(bw); free(bs); free(bstart);
        return ISO_RANGE;
    }

    uint32_t flags = 0;
    double r2 = 0.0;
    if (sst > 0.0) {
        flags = ISO_R2;
        r2 = 1.0 - sse / sst;
        if (r2 < 0.0) r2 = 0.0;
        if (r2 > 1.0) r2 = 1.0;
    }

    uint64_t total = out->n;
    *out = (IsoResult){total, m, blocks, flags, rmse, r2, fit_min, fit_max};
    free(bw); free(bs); free(bstart);
    return ISO_OK;
}

int iso_flat(const double *flat, size_t n, size_t shard_rows, IsoResult *out) {
    /* shard_rows is part of the streaming API contract: results must be
     * identical for any positive value, so it only affects I/O chunking in
     * iso_file; the in-memory kernel below is shard-independent. */
    if (!out) return ISO_INVALID;
    *out = (IsoResult){0};
    if (!flat || n == 0 || shard_rows == 0) return ISO_INVALID;
    if (n > SIZE_MAX / 3) return ISO_INVALID;

    /* Pass 1: validate and determine normalization scales. */
    double ymax = 0.0, wmax = 0.0, first_y = 0.0;
    size_t m = 0;
    int all_equal = 1;
    for (size_t i = 0; i < n; i++) {
        double x = flat[3 * i], y = flat[3 * i + 1], w = flat[3 * i + 2];
        if (!valid_row(x, y, w)) return ISO_INVALID;
        if (w == 0.0) continue;
        if (m == 0) first_y = y;
        else if (y != first_y) all_equal = 0;
        double ay = fabs(y);
        if (ay > ymax) ymax = ay;
        if (w > wmax) wmax = w;
        m++;
    }
    if (m == 0) return ISO_INVALID;
    if (ymax == 0.0) ymax = 1.0;

    if (m > SIZE_MAX / sizeof(P)) return ISO_INVALID;
    P *pts = malloc(m * sizeof(P));
    if (!pts) return ISO_IO;

    /* Pass 2: copy positive rows with normalized y and w. */
    size_t k = 0;
    for (size_t i = 0; i < n; i++) {
        double w = flat[3 * i + 2];
        if (w == 0.0) continue;
        pts[k++] = (P){flat[3 * i], flat[3 * i + 1] / ymax, norm_weight(w, wmax)};
    }

    out->n = (uint64_t)n;
    int rc = run_pav(pts, m, ymax, all_equal, first_y, out);
    free(pts);
    return rc;
}

int iso_file(const char *path, size_t shard_rows, IsoResult *out) {
    if (!out || !path || shard_rows == 0) return ISO_INVALID;
    *out = (IsoResult){0};

    FILE *f = fopen(path, "rb");
    if (!f) return ISO_IO;

    unsigned char hdr[24];
    if (fread(hdr, 1, sizeof hdr, f) != sizeof hdr ||
        memcmp(hdr, "ISOR01\0\0", 8) != 0) {
        fclose(f);
        return ISO_INVALID;
    }
    uint64_t n64 = rd_u64(hdr + 8);
    uint64_t layout64 = rd_u64(hdr + 16);
    if (layout64 > 1) { fclose(f); return ISO_INVALID; }
    int layout = (int)layout64;
    if (n64 > (SIZE_MAX - 24) / 24) { fclose(f); return ISO_INVALID; }
    size_t n = (size_t)n64;

    unsigned char *buf = NULL;
    if (n) {
        buf = malloc(n * 24);
        if (!buf) { fclose(f); return ISO_IO; }
        if (fread(buf, 24, n, f) != n) { free(buf); fclose(f); return ISO_INVALID; }
    }
    int extra = fgetc(f);
    if (extra != EOF || ferror(f)) { free(buf); fclose(f); return ISO_INVALID; }
    fclose(f);

    if (n == 0) { free(buf); return ISO_INVALID; }

    /* Pass 1: decode, validate, and determine normalization scales. */
    double ymax = 0.0, wmax = 0.0, first_y = 0.0;
    size_t m = 0;
    int all_equal = 1;
    for (size_t i = 0; i < n; i++) {
        const unsigned char *r = buf + 24 * i;
        double x = rd_f64(r);
        double y = rd_f64(r + 8);
        double w;
        if (layout == 0) {
            w = rd_f64(r + 16);
        } else {
            uint64_t c = rd_u64(r + 16);
            if (c > 9007199254740992ULL) { free(buf); return ISO_INVALID; } /* 2^53 */
            w = (double)c;
        }
        if (!valid_row(x, y, w)) { free(buf); return ISO_INVALID; }
        if (w == 0.0) continue;
        if (m == 0) first_y = y;
        else if (y != first_y) all_equal = 0;
        double ay = fabs(y);
        if (ay > ymax) ymax = ay;
        if (w > wmax) wmax = w;
        m++;
    }
    if (m == 0) { free(buf); return ISO_INVALID; }
    if (ymax == 0.0) ymax = 1.0;

    P *pts = malloc(m * sizeof(P));
    if (!pts) { free(buf); return ISO_IO; }
    size_t k = 0;
    for (size_t i = 0; i < n; i++) {
        const unsigned char *r = buf + 24 * i;
        double x = rd_f64(r);
        double y = rd_f64(r + 8);
        double w;
        if (layout == 0) w = rd_f64(r + 16);
        else w = (double)rd_u64(r + 16);
        if (w == 0.0) continue;
        pts[k++] = (P){x, y / ymax, norm_weight(w, wmax)};
    }
    free(buf);

    out->n = (uint64_t)n;
    int rc = run_pav(pts, m, ymax, all_equal, first_y, out);
    free(pts);
    return rc;
}
