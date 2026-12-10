#include "rankcorr.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    double x, y, w;
    double rx, ry;
    size_t idx;
} Row;

static int cmp_x(const void *a, const void *b)
{
    double xa = ((const Row *)a)->x, xb = ((const Row *)b)->x;
    return xa < xb ? -1 : (xa > xb ? 1 : 0);
}

static int cmp_y(const void *a, const void *b)
{
    double ya = ((const Row *)a)->y, yb = ((const Row *)b)->y;
    return ya < yb ? -1 : (ya > yb ? 1 : 0);
}

int rankcorr_flat(const double *flat, size_t n, size_t shard_rows, RankCorrResult *out)
{
    (void)shard_rows;
    if (!flat || !out || !n)
        return RANKCORR_INVALID;
    Row *r = (Row *)malloc(n * sizeof(Row));
    if (!r)
        return RANKCORR_IO;

    size_t m = 0;
    double W = 0.0;
    for (size_t i = 0; i < n; i++) {
        double w = flat[3 * i + 2];
        if (w <= 0.0)
            continue;
        r[m].x = flat[3 * i];
        r[m].y = flat[3 * i + 1];
        r[m].w = w;
        r[m].rx = 0.0;
        r[m].ry = 0.0;
        r[m].idx = m;
        W += w;
        m++;
    }
    if (!m) {
        free(r);
        return RANKCORR_INVALID;
    }

    /* Buggy Spearman rank assignment: ignores ties (-0.0/+0.0 and equal values), uses direct W^3. */
    qsort(r, m, sizeof(Row), cmp_x);
    double cum = 0.0, sum_wx2 = 0.0, sum_wx3 = 0.0;
    for (size_t i = 0; i < m; i++) {
        r[i].rx = cum + 0.5 * r[i].w;
        cum += r[i].w;
        sum_wx2 += r[i].w * r[i].w;
        sum_wx3 += r[i].w * r[i].w * r[i].w;
    }

    qsort(r, m, sizeof(Row), cmp_y);
    cum = 0.0;
    double sum_wy3 = 0.0;
    for (size_t i = 0; i < m; i++) {
        r[i].ry = cum + 0.5 * r[i].w;
        cum += r[i].w;
        sum_wy3 += r[i].w * r[i].w * r[i].w;
    }

    double half_w = 0.5 * W;
    double cov = 0.0, vx = 0.0, vy = 0.0;
    for (size_t i = 0; i < m; i++) {
        double cx = r[i].rx - half_w;
        double cy = r[i].ry - half_w;
        cov += r[i].w * cx * cy;
        vx += r[i].w * cx * cx;
        vy += r[i].w * cy * cy;
    }
    double rho = cov / sqrt(vx * vy);
    double tie_x = 1.0 - sum_wx3 / (W * W * W);
    double tie_y = 1.0 - sum_wy3 / (W * W * W);

    /* Buggy O(n^2) Somers' D: direct (x_i - x_j) & w_i * w_j overflow/underflow, wrong denominator, no degeneracy guard. */
    double conc = 0.0, disc = 0.0;
    for (size_t i = 0; i < m; i++) {
        for (size_t j = i + 1; j < m; j++) {
            double prod = (r[i].x - r[j].x) * (r[i].y - r[j].y);
            double ww = r[i].w * r[j].w;
            if (prod > 0.0)
                conc += ww;
            else if (prod < 0.0)
                disc += ww;
        }
    }
    double sd = (2.0 * (conc - disc)) / (W * W - sum_wx2);

    *out = (RankCorrResult){
        .n = (uint64_t)n,
        .positive = (uint64_t)m,
        .unique_pairs = (uint64_t)m,
        .effective_weight = W,
        .rho = rho,
        .somers_d = sd,
        .tie_correction_x = tie_x,
        .tie_correction_y = tie_y,
        .has_rho = 1,
        .has_somers_d = 1,
    };
    free(r);
    return RANKCORR_OK;
}

int rankcorr_file(const char *path, size_t shard_rows, RankCorrResult *out)
{
    FILE *f = fopen(path, "rb");
    if (!f)
        return RANKCORR_IO;
    unsigned char h[24];
    if (fread(h, 1, 24, f) != 24 || memcmp(h, "RKCR01\0\0", 8) != 0) {
        fclose(f);
        return RANKCORR_INVALID;
    }
    uint64_t n = 0;
    memcpy(&n, h + 8, 8);
    double *buf = (double *)malloc((size_t)n * 24);
    if (!buf) {
        fclose(f);
        return RANKCORR_IO;
    }
    size_t got = fread(buf, 24, (size_t)n, f);
    fclose(f);
    int rc = got == n ? rankcorr_flat(buf, (size_t)n, shard_rows, out) : RANKCORR_INVALID;
    free(buf);
    return rc;
}
