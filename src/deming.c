#include "deming.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int solve(const double *flat, size_t n, double ratio, DemingResult *res) {
    if (!flat || !res || n == 0 || ratio <= 0) return DEMING_INVALID;
    double wsum = 0, sx = 0, sy = 0, sxx = 0, syy = 0, sxy = 0;
    uint64_t pos = 0;
    for (size_t i = 0; i < n; i++) {
        double x = flat[3 * i], y = flat[3 * i + 1], w = flat[3 * i + 2];
        if (w <= 0) continue;
        pos++;
        wsum += w;
        sx += w * x;
        sy += w * y;
        sxx += w * x * x;
        syy += w * y * y;
        sxy += w * x * y;
    }
    if (!pos) return DEMING_INVALID;
    double mx = sx / wsum, my = sy / wsum;
    double cxx = sxx - wsum * mx * mx;
    double cyy = syy - wsum * my * my;
    double cxy = sxy - wsum * mx * my;
    double gap = cyy - ratio * cxx;
    double root = sqrt(gap * gap + 4.0 * ratio * cxy * cxy);
    double b = cxy == 0 ? 0.0 : (gap + root) / (2.0 * cxy);
    double a = my - b * mx;
    double num = ratio * (cyy - 2.0 * b * cxy + b * b * cxx);
    double rmse = sqrt(num > 0 ? num / ((ratio + b * b) * wsum) : 0.0);
    double major = (ratio * cxx + cyy + root) / 2.0;
    double minor = (ratio * cxx + cyy - root) / 2.0;
    *res = (DemingResult){
        .n = n, .positive = pos, .flags = DEMING_FIT | DEMING_LINEAR,
        .slope = b, .intercept = a, .orth_rmse = rmse,
        .pearson_r = cxy / sqrt(cxx * cyy),
        .var_explained = major > 0 ? 1.0 - (minor > 0 ? minor : 0.0) / major : 0.0,
    };
    return DEMING_OK;
}

int deming_flat(const double *flat, size_t n, double ratio, size_t shard_rows, DemingResult *res) {
    (void)shard_rows;
    return solve(flat, n, ratio, res);
}

int deming_file(const char *path, double ratio, size_t shard_rows, DemingResult *res) {
    (void)shard_rows;
    FILE *f = fopen(path, "rb");
    if (!f) return DEMING_IO;
    unsigned char hdr[24];
    if (fread(hdr, 1, 24, f) != 24 || memcmp(hdr, "DEMG01\0\0", 8) != 0) {
        fclose(f);
        return DEMING_INVALID;
    }
    uint64_t n = 0;
    memcpy(&n, hdr + 8, 8);
    double *buf = malloc((size_t)n * 3 * sizeof(double));
    if (!buf) { fclose(f); return DEMING_IO; }
    if (fread(buf, 24, (size_t)n, f) != (size_t)n) { free(buf); fclose(f); return DEMING_INVALID; }
    fclose(f);
    int rc = solve(buf, (size_t)n, ratio, res);
    free(buf);
    return rc;
}
