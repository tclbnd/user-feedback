#include "exp.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int exp_flat(const double *flat, size_t n, double tau, size_t shard_rows, ExpResult *out) {
    (void)shard_rows;
    if (!flat || !out || !n) return EXP_INVALID;
    size_t pos = 0;
    double W = 0, sx = 0, sy = 0, sxx = 0, sxy = 0;
    for (size_t i = 0; i < n; i++) {
        double x = flat[3 * i], y = flat[3 * i + 1], w = flat[3 * i + 2];
        if (w <= 0.0) continue;
        pos++;
        W += w; sx += w * x; sy += w * y; sxx += w * x * x; sxy += w * x * y;
    }
    if (pos < 2 || W <= 0.0) return EXP_INVALID;
    double den = W * sxx - sx * sx;
    if (den == 0.0) return EXP_INVALID;
    double a = (W * sxy - sx * sy) / den;
    double b = (sy - a * sx) / W;
    double ybar = sy / W, lopt = 0, lnull = 0, wab = 0;
    for (size_t i = 0; i < n; i++) {
        double x = flat[3 * i], y = flat[3 * i + 1], w = flat[3 * i + 2];
        if (w <= 0.0) continue;
        double r = y - (a * x + b), rn = y - ybar;
        lopt += w * (r < 0 ? 1.0 - tau : tau) * r * r;
        lnull += w * (rn < 0 ? 1.0 - tau : tau) * rn * rn;
        if (r > 0.0) wab += w;
    }
    *out = (ExpResult){
        n, pos, lnull > 0.0 ? EXP_PSEUDO_R2 : 0u, tau, a, b,
        sqrt(lopt / W), lnull > 0.0 ? 1.0 - lopt / lnull : 0.0, wab / W
    };
    return EXP_OK;
}

int exp_file(const char *path, double tau, size_t shard_rows, ExpResult *out) {
    FILE *f = fopen(path, "rb");
    if (!f) return EXP_IO;
    unsigned char h[24];
    if (fread(h, 1, 24, f) != 24 || memcmp(h, "EXPR01\0\0", 8)) { fclose(f); return EXP_INVALID; }
    uint64_t n = 0; memcpy(&n, h + 8, 8);
    double *buf = malloc((size_t)n * 24);
    if (!buf) { fclose(f); return EXP_IO; }
    size_t got = fread(buf, 24, (size_t)n, f); fclose(f);
    int rc = got == n ? exp_flat(buf, (size_t)n, tau, shard_rows, out) : EXP_INVALID;
    free(buf);
    return rc;
}
