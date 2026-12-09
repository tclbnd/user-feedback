#include "iso.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { double x, y, w; } P;
typedef struct { size_t s, e; double w, sy, avg; } B;

static int cmp_p(const void *a, const void *b) {
    double xa = ((const P *)a)->x, xb = ((const P *)b)->x;
    return xa < xb ? -1 : (xa > xb ? 1 : 0);
}

int iso_flat(const double *flat, size_t n, size_t shard_rows, IsoResult *out) {
    (void)shard_rows;
    if (!flat || !out || !n) return ISO_INVALID;
    P *p = malloc(n * sizeof(P));
    B *st = malloc(n * sizeof(B));
    if (!p || !st) { free(p); free(st); return ISO_IO; }
    size_t m = 0; double W = 0, sy = 0;
    for (size_t i = 0; i < n; i++) {
        if (flat[3 * i + 2] <= 0) continue;
        p[m++] = (P){flat[3 * i], flat[3 * i + 1], flat[3 * i + 2]};
        W += flat[3 * i + 2]; sy += flat[3 * i + 2] * flat[3 * i + 1];
    }
    if (!m) { free(p); free(st); return ISO_INVALID; }
    qsort(p, m, sizeof(P), cmp_p);
    size_t top = 0;
    for (size_t i = 0; i < m; i++) {
        B c = {i, i + 1, p[i].w, p[i].w * p[i].y, p[i].y};
        while (top > 0 && st[top - 1].avg > c.avg) {
            B prev = st[--top];
            c.s = prev.s; c.w += prev.w; c.sy += prev.sy; c.avg = c.sy / c.w;
        }
        st[top++] = c;
    }
    double ybar = sy / W, sse = 0, sst = 0;
    for (size_t b = 0; b < top; b++)
        for (size_t k = st[b].s; k < st[b].e; k++) {
            double d = p[k].y - st[b].avg, t = p[k].y - ybar;
            sse += p[k].w * d * d; sst += p[k].w * t * t;
        }
    *out = (IsoResult){n, m, top, sst > 0 ? ISO_R2 : 0u, sqrt(sse / W), sst > 0 ? 1.0 - sse / sst : 0.0, st[0].avg, st[top - 1].avg};
    free(p); free(st);
    return ISO_OK;
}

int iso_file(const char *path, size_t shard_rows, IsoResult *out) {
    FILE *f = fopen(path, "rb");
    if (!f) return ISO_IO;
    unsigned char h[24];
    if (fread(h, 1, 24, f) != 24 || memcmp(h, "ISOR01\0\0", 8)) { fclose(f); return ISO_INVALID; }
    uint64_t n = 0; memcpy(&n, h + 8, 8);
    double *buf = malloc((size_t)n * 24);
    if (!buf) { fclose(f); return ISO_IO; }
    size_t got = fread(buf, 24, (size_t)n, f); fclose(f);
    int rc = got == n ? iso_flat(buf, (size_t)n, shard_rows, out) : ISO_INVALID;
    free(buf);
    return rc;
}
