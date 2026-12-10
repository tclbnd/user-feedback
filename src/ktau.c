#include "ktau.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { double x, y, w; } P;

static int cmp_x(const void *a, const void *b) {
    double xa = ((const P *)a)->x, xb = ((const P *)b)->x;
    return xa < xb ? -1 : (xa > xb ? 1 : 0);
}

static void merge_count(P *p, P *t, size_t lo, size_t hi, double *c, double *d) {
    if (hi - lo <= 1) return;
    size_t mid = lo + (hi - lo) / 2, i = lo, j = mid, k = lo;
    merge_count(p, t, lo, mid, c, d);
    merge_count(p, t, mid, hi, c, d);
    double wl = 0.0, ws = 0.0;
    for (size_t u = lo; u < mid; u++) wl += p[u].w;
    while (i < mid && j < hi) {
        if (p[i].y <= p[j].y) { ws += p[i].w; t[k++] = p[i++]; }
        else { *c += 2.0 * p[j].w * ws; *d += 2.0 * p[j].w * (wl - ws); t[k++] = p[j++]; }
    }
    while (i < mid) t[k++] = p[i++];
    while (j < hi) { *c += 2.0 * p[j].w * wl; t[k++] = p[j++]; }
    memcpy(p + lo, t + lo, (hi - lo) * sizeof(P));
}

int ktau_flat(const double *flat, size_t n, size_t shard_rows, KtauResult *out) {
    (void)shard_rows;
    if (!flat || !out || !n) return KTAU_INVALID;
    P *p = malloc(n * sizeof(P)), *t = malloc(n * sizeof(P));
    if (!p || !t) { free(p); free(t); return KTAU_IO; }
    size_t m = 0; double W = 0.0, w2 = 0.0;
    for (size_t i = 0; i < n; i++) {
        double w = flat[3 * i + 2];
        if (w <= 0.0) continue;
        p[m++] = (P){flat[3 * i], flat[3 * i + 1], w};
        W += w; w2 += w * w;
    }
    if (!m) { free(p); free(t); return KTAU_INVALID; }
    qsort(p, m, sizeof(P), cmp_x);
    double c = 0.0, d = 0.0;
    merge_count(p, t, 0, m, &c, &d);
    double inv = 1.0 / (W * W), cs = c * inv, ds = d * inv, den = 1.0 - w2 * inv;
    uint32_t fl = den > 0.0 ? (KTAU_TAU_B | KTAU_SOMERS_D) : 0u;
    double val = den > 0.0 ? (cs - ds) / den : 0.0;
    *out = (KtauResult){n, m, m, fl, val, val, cs, ds};
    free(p); free(t);
    return KTAU_OK;
}

int ktau_file(const char *path, size_t shard_rows, KtauResult *out) {
    FILE *f = fopen(path, "rb");
    if (!f) return KTAU_IO;
    unsigned char h[24];
    if (fread(h, 1, 24, f) != 24 || memcmp(h, "KTAU01\0\0", 8)) { fclose(f); return KTAU_INVALID; }
    uint64_t n = 0; memcpy(&n, h + 8, 8);
    double *buf = malloc((size_t)n * 24);
    if (!buf) { fclose(f); return KTAU_IO; }
    size_t got = fread(buf, 24, (size_t)n, f); fclose(f);
    int rc = got == n ? ktau_flat(buf, (size_t)n, shard_rows, out) : KTAU_INVALID;
    free(buf);
    return rc;
}
