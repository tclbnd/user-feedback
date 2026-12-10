#include "distcmp.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    double val;
    double w;
    int grp;
} Row;

static int cmp_row(const void *a, const void *b)
{
    double va = ((const Row *)a)->val;
    double vb = ((const Row *)b)->val;
    return va < vb ? -1 : (va > vb ? 1 : 0);
}

int distcmp_flat(const double *flat, size_t n, size_t shard_rows, DistCmpResult *out)
{
    (void)shard_rows;
    if (!flat || !out || !n)
        return DISTCMP_INVALID;
    Row *r = (Row *)malloc(n * sizeof(Row));
    if (!r)
        return DISTCMP_IO;

    size_t m = 0;
    double W0 = 0.0, W1 = 0.0;
    for (size_t i = 0; i < n; i++) {
        double w = flat[3 * i + 1];
        /* Bug: skips negative weights silently and skips validating zero-weight rows & group values. */
        if (w <= 0.0)
            continue;
        int g = (flat[3 * i + 2] == 0.0) ? 0 : 1;
        r[m].val = flat[3 * i];
        r[m].w = w;
        r[m].grp = g;
        if (g == 0)
            W0 += w;
        else
            W1 += w;
        m++;
    }
    if (!m) {
        free(r);
        return DISTCMP_INVALID;
    }

    qsort(r, m, sizeof(Row), cmp_row);

    /* Buggy scan: no same-coordinate merging, no -0.0 normalization, W0*W1 overflows/underflows,
       no compensated summation, no suffix scan, >= breaks minimum-coordinate ks_at rule,
       and direct x[i+1]-x[i] / span overflows or divides 0/0. */
    double cum0 = 0.0, cum1 = 0.0;
    double denom = W0 * W1;
    double best_abs = -1.0, best_signed = 0.0, best_at = r[0].val;
    double w1 = 0.0;

    for (size_t i = 0; i < m; i++) {
        if (r[i].grp == 0)
            cum0 += r[i].w;
        else
            cum1 += r[i].w;
        double d = (cum0 * W1 - cum1 * W0) / denom;
        double ad = fabs(d);
        if (ad >= best_abs) {
            best_abs = ad;
            best_signed = d;
            best_at = r[i].val;
        }
        if (i + 1 < m) {
            double dx = r[i + 1].val - r[i].val;
            w1 += ad * dx;
        }
    }

    double span = r[m - 1].val - r[0].val;
    double w1_norm = w1 / span;

    *out = (DistCmpResult){
        .n = (uint64_t)n,
        .positive = (uint64_t)m,
        .unique_points = (uint64_t)m,
        .weight_0 = W0,
        .weight_1 = W1,
        .ks_stat = best_abs,
        .ks_at = best_at,
        .ks_signed = best_signed,
        .w1_distance = w1,
        .w1_normalized = w1_norm,
    };
    free(r);
    return DISTCMP_OK;
}

int distcmp_file(const char *path, size_t shard_rows, DistCmpResult *out)
{
    FILE *f = fopen(path, "rb");
    if (!f)
        return DISTCMP_IO;
    unsigned char h[24];
    if (fread(h, 1, 24, f) != 24 || memcmp(h, "DCMP01\0\0", 8) != 0) {
        fclose(f);
        return DISTCMP_INVALID;
    }
    uint64_t n = 0;
    memcpy(&n, h + 8, 8);
    double *buf = (double *)malloc((size_t)n * 24);
    if (!buf) {
        fclose(f);
        return DISTCMP_IO;
    }
    size_t got = fread(buf, 24, (size_t)n, f);
    fclose(f);
    int rc = got == n ? distcmp_flat(buf, (size_t)n, shard_rows, out) : DISTCMP_INVALID;
    free(buf);
    return rc;
}
