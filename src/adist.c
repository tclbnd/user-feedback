#include "adist.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { double g, v, w; } R;

static int cmp_v(const void *a, const void *b) {
    double va = ((const R *)a)->v, vb = ((const R *)b)->v;
    return va < vb ? -1 : (va > vb ? 1 : 0);
}

int adist_flat(const double *flat, size_t n, size_t shard_rows, AdistResult *out) {
    (void)shard_rows;
    if (!flat || !out || !n) return ADIST_INVALID;
    R *r = malloc(n * sizeof(R));
    if (!r) return ADIST_IO;
    size_t m = 0; double W0 = 0.0, W1 = 0.0;
    for (size_t i = 0; i < n; i++) {
        double w = flat[3 * i + 2];
        if (w <= 0.0) continue;
        double g = flat[3 * i];
        r[m++] = (R){g, flat[3 * i + 1], w};
        if (g == 0.0) W0 += w; else W1 += w;
    }
    if (!m) { free(r); return ADIST_INVALID; }
    qsort(r, m, sizeof(R), cmp_v);
    double W = W0 + W1, F = 0.0, G = 0.0, H = 0.0;
    double ks = 0.0, cvm = 0.0, ad = 0.0, area = 0.0;
    for (size_t i = 0; i + 1 < m; i++) {
        if (r[i].g == 0.0) F += r[i].w / W0; else G += r[i].w / W1;
        double h = r[i].w / W, d = F - G;
        H += h;
        if (fabs(d) > ks) ks = fabs(d);
        cvm += h * d * d;
        ad += h * d * d / (H * (1.0 - H));
        area += h * d;
    }
    *out = (AdistResult){n, m, m, ks, cvm, ad, area};
    free(r);
    return ADIST_OK;
}

int adist_file(const char *path, size_t shard_rows, AdistResult *out) {
    FILE *f = fopen(path, "rb");
    if (!f) return ADIST_IO;
    unsigned char h[24];
    if (fread(h, 1, 24, f) != 24 || memcmp(h, "ADST01\0\0", 8)) { fclose(f); return ADIST_INVALID; }
    uint64_t n = 0; memcpy(&n, h + 8, 8);
    double *buf = malloc((size_t)n * 24);
    if (!buf) { fclose(f); return ADIST_IO; }
    size_t got = fread(buf, 24, (size_t)n, f); fclose(f);
    int rc = got == n ? adist_flat(buf, (size_t)n, shard_rows, out) : ADIST_INVALID;
    free(buf);
    return rc;
}
