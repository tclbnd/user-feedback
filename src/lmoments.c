#include "lmoments.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int lmom_flat(const double *flat, size_t n, size_t shard_rows, LmomentResult *out) {
    (void)shard_rows;
    if (!flat || !out || !n) return LMOM_INVALID;
    double wtot = 0, cum = 0, b0 = 0, b1 = 0, b2 = 0, b3 = 0;
    uint64_t pos = 0;
    for (size_t i = 0; i < n; i++) if (flat[2 * i + 1] > 0) { wtot += flat[2 * i + 1]; pos++; }
    if (!pos) return LMOM_INVALID;
    for (size_t i = 0; i < n; i++) {
        double x = flat[2 * i], w = flat[2 * i + 1];
        if (w <= 0) continue;
        double f0 = cum / wtot; cum += w; double f1 = cum / wtot;
        b0 += x * (f1 - f0);
        b1 += x * (f1 * f1 - f0 * f0) * 0.5;
        b2 += x * (f1 * f1 * f1 - f0 * f0 * f0) / 3.0;
        b3 += x * (f1 * f1 * f1 * f1 - f0 * f0 * f0 * f0) * 0.25;
    }
    double l2 = 2 * b1 - b0;
    *out = (LmomentResult){n, pos, l2 > 0 ? LMOM_SCALE : 0u, b0, l2, l2 > 0 ? (6 * b2 - 6 * b1 + b0) / l2 : 0, l2 > 0 ? (20 * b3 - 30 * b2 + 12 * b1 - b0) / l2 : 0};
    return LMOM_OK;
}

int lmom_file(const char *path, size_t shard_rows, LmomentResult *out) {
    FILE *f = fopen(path, "rb");
    if (!f) return LMOM_IO;
    unsigned char h[24];
    if (fread(h, 1, 24, f) != 24 || memcmp(h, "LMOM01\0\0", 8)) { fclose(f); return LMOM_INVALID; }
    uint64_t n = 0; memcpy(&n, h + 8, 8);
    double *buf = malloc((size_t)n * 16);
    if (!buf) { fclose(f); return LMOM_IO; }
    size_t got = fread(buf, 16, (size_t)n, f); fclose(f);
    int rc = got == n ? lmom_flat(buf, (size_t)n, shard_rows, out) : LMOM_INVALID;
    free(buf);
    return rc;
}
