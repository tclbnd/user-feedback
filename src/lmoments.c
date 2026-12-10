#include "lmoments.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* One weighted atom of the empirical distribution. */
typedef struct {
    double x; /* reading */
    double w; /* weight (finite, >= 0) */
} Atom;

/* Neumaier compensated running sum. */
typedef struct {
    double s, c;
} NSum;

static void nadd(NSum *a, double v) {
    double t = a->s + v;
    if (fabs(a->s) >= fabs(v)) a->c += (a->s - t) + v;
    else a->c += (v - t) + a->s;
    a->s = t;
}

static double nval(const NSum *a) { return a->s + a->c; }

static int atom_cmp(const void *pa, const void *pb) {
    const Atom *a = (const Atom *)pa, *b = (const Atom *)pb;
    return (a->x > b->x) - (a->x < b->x);
}

static uint64_t rd_le64(const unsigned char *p) {
    uint64_t v = 0;
    for (int k = 7; k >= 0; k--) v = (v << 8) | (uint64_t)p[k];
    return v;
}

/*
 * Core estimator. Takes a mutable scratch buffer of n atoms (sorted and
 * merged in place) and fills `out`. Returns an LmomentStatus code.
 *
 * Numerical scheme: weights are normalised by their maximum (so weight
 * sums never overflow), readings are shifted by the minimum and scaled by
 * s = max|x| (so the working variable y in [0, 2] is immune to baseline
 * offsets, unit rescaling and wide spans across +/-1e308). l1 is recovered
 * as s * sum((x/s) p) whose terms are bounded by 1, and the higher
 * L-moments are shift/scale invariant, so they are computed from y and
 * mapped back. Only genuine overflow of the final l1/l2 is LMOM_RANGE.
 */
static int lmom_core(Atom *a, size_t n, uint64_t rows, LmomentResult *out) {
    uint64_t positive = 0;
    double wmax = 0.0;
    for (size_t i = 0; i < n; i++) {
        double x = a[i].x, w = a[i].w;
        if (!isfinite(x) || !isfinite(w) || w < 0.0) return LMOM_INVALID;
        if (w > 0.0) {
            positive++;
            if (w > wmax) wmax = w;
        }
    }
    if (!positive) return LMOM_INVALID;

    qsort(a, n, sizeof(Atom), atom_cmp);

    /* Merge atoms with identical readings into single atoms. */
    size_t m = 0, i = 0;
    while (i < n) {
        size_t j = i + 1;
        NSum w = {a[i].w, 0.0};
        while (j < n && a[j].x == a[i].x) nadd(&w, a[j++].w);
        a[m].x = a[i].x;
        a[m].w = nval(&w);
        m++;
        i = j;
    }

    /* Zero-weight rows are validated above but isolated from the stats,
       including the data range used for scaling. */
    size_t lo = 0, hi = m;
    while (lo < m && a[lo].w == 0.0) lo++;
    while (hi > lo && a[hi - 1].w == 0.0) hi--;
    double xmin = a[lo].x, xmax = a[hi - 1].x;

    out->n = rows;
    out->positive = positive;
    out->flags = 0;
    out->l1 = xmin;
    out->l2 = 0.0;
    out->l_skew = 0.0;
    out->l_kurt = 0.0;

    if (xmin == xmax) return LMOM_OK; /* single distinct reading: l2 == 0 */

    double s = fmax(fabs(xmin), fabs(xmax)); /* > 0 here */
    double cs = xmin / s;

    NSum qw = {0, 0};
    for (size_t k = lo; k < hi; k++)
        if (a[k].w > 0.0) nadd(&qw, a[k].w / wmax);
    double qtot = nval(&qw);

    NSum cum = {0, 0}, acc = {0, 0}, b0 = {0, 0}, b1 = {0, 0}, b2 = {0, 0}, b3 = {0, 0};
    for (size_t k = lo; k < hi; k++) {
        double w = a[k].w;
        if (w == 0.0) continue;
        double f0 = nval(&cum) / qtot;
        nadd(&cum, w / wmax);
        double f1 = nval(&cum) / qtot;
        double xs = a[k].x / s;
        double y = xs - cs;
        double d = f1 - f0;
        nadd(&acc, xs * d);
        nadd(&b0, y * d);
        nadd(&b1, y * d * (f1 + f0) * 0.5);
        nadd(&b2, y * d * (f1 * f1 + f1 * f0 + f0 * f0) / 3.0);
        nadd(&b3, y * d * (f1 + f0) * (f1 * f1 + f0 * f0) * 0.25);
    }

    double b0v = nval(&b0), b1v = nval(&b1), b2v = nval(&b2), b3v = nval(&b3);
    double l1 = s * nval(&acc);
    double l2y = 2.0 * b1v - b0v;
    double l2 = s * l2y;
    if (!isfinite(l1) || !isfinite(l2)) return LMOM_RANGE;

    out->l1 = l1;
    if (l2y > 0.0) {
        double l3y = 6.0 * b2v - 6.0 * b1v + b0v;
        double l4y = 20.0 * b3v - 30.0 * b2v + 12.0 * b1v - b0v;
        double t3 = l3y / l2y, t4 = l4y / l2y;
        out->flags = LMOM_SCALE;
        out->l2 = l2;
        out->l_skew = fmin(1.0, fmax(-1.0, t3));
        out->l_kurt = fmin(1.0, fmax(-0.25, t4));
    }
    return LMOM_OK;
}

int lmom_flat(const double *flat, size_t n, size_t shard_rows, LmomentResult *out) {
    if (!flat || !out || !n || !shard_rows) return LMOM_INVALID;
    if (n > SIZE_MAX / sizeof(Atom)) return LMOM_INVALID;
    Atom *a = (Atom *)malloc(n * sizeof(Atom));
    if (!a) return LMOM_IO;
    memcpy(a, flat, n * sizeof(Atom));
    int rc = lmom_core(a, n, (uint64_t)n, out);
    free(a);
    return rc;
}

int lmom_file(const char *path, size_t shard_rows, LmomentResult *out) {
    if (!path || !out || !shard_rows) return LMOM_INVALID;
    FILE *f = fopen(path, "rb");
    if (!f) return LMOM_IO;
    if (fseek(f, 0, SEEK_END) != 0) { fclose(f); return LMOM_IO; }
    long sz = ftell(f);
    if (sz < 0 || fseek(f, 0, SEEK_SET) != 0) { fclose(f); return LMOM_IO; }
    if (sz < 24 || ((uint64_t)sz - 24u) % 16u) { fclose(f); return LMOM_INVALID; }
    uint64_t n = ((uint64_t)sz - 24u) / 16u;

    unsigned char h[24];
    if (fread(h, 1, 24, f) != 24) { fclose(f); return LMOM_INVALID; }
    if (memcmp(h, "LMOM01\0\0", 8) != 0) { fclose(f); return LMOM_INVALID; }
    uint64_t hn = rd_le64(h + 8), layout = rd_le64(h + 16);
    if (layout > 1 || hn != n || n == 0) { fclose(f); return LMOM_INVALID; }
    if (n > SIZE_MAX / sizeof(Atom)) { fclose(f); return LMOM_INVALID; }

    Atom *a = (Atom *)malloc((size_t)n * sizeof(Atom));
    if (!a) { fclose(f); return LMOM_IO; }
    size_t got = 0;
    while (got < n) {
        size_t want = (size_t)n - got;
        if (want > shard_rows) want = shard_rows;
        if (fread((char *)a + got * sizeof(Atom), sizeof(Atom), want, f) != want) {
            free(a);
            fclose(f);
            return LMOM_INVALID;
        }
        got += want;
    }
    fclose(f);

    /* Normalise both on-disk layouts to native (double, double) atoms. */
    for (size_t k = 0; k < n; k++) {
        unsigned char *rec = (unsigned char *)(a + k);
        uint64_t xb = rd_le64(rec), wb = rd_le64(rec + 8);
        double x, w;
        memcpy(&x, &xb, 8);
        if (layout == 1) {
            if (wb > ((uint64_t)1 << 53)) { free(a); return LMOM_INVALID; }
            w = (double)wb;
        } else {
            memcpy(&w, &wb, 8);
        }
        a[k].x = x;
        a[k].w = w;
    }

    int rc = lmom_core(a, (size_t)n, n, out);
    free(a);
    return rc;
}
