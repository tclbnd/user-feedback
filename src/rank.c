#include "rank.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int rank_audit_buffer(const double *rows, size_t n, size_t shard_rows, RankResult *out) {
    if (!rows || !out || !n || n > UINT32_MAX || n > SIZE_MAX / 24 || !shard_rows) return RANK_INVALID;
    size_t count = 0;
    double sx = 0, sy = 0, xx = 0, yy = 0, xy = 0;
    for (size_t i = 0; i < n; i++) {
        double x = rows[3*i], y = rows[3*i+1], w = rows[3*i+2];
        if (!isfinite(x) || !isfinite(y) || !isfinite(w) || w < 0) return RANK_INVALID;
        if (!w) continue;
        count++;
        sx += x; sy += y;
        xx += x*x; yy += y*y; xy += x*y;
    }
    if (!count || !isfinite(xx) || !isfinite(yy)) return RANK_INVALID;
    xx -= sx*sx / count; yy -= sy*sy / count; xy -= sx*sy / count;
    *out = (RankResult){
        .n = n, .positive = count, .rank_mean_x = 0.5, .rank_mean_y = 0.5,
        .rank_variance_x = xx / count, .rank_variance_y = yy / count, .median_delta = (sx - sy) / count,
        .rho_s = xx > 0 && yy > 0 ? xy / sqrt(xx) / sqrt(yy) : 0,
        .rank_variance_ratio = yy > 0 ? xx / yy : 0,
        .has_rho = xx > 0 && yy > 0, .has_ratio = yy > 0,
    };
    return isfinite(out->median_delta) ? RANK_OK : RANK_RANGE;
}

int rank_audit_file(const char *path, size_t shard_rows, RankResult *out) {
    FILE *file = fopen(path, "rb");
    if (!file) return RANK_IO;
    uint64_t header[3];
    int status = RANK_INVALID;
    if (fread(header, sizeof header, 1, file) == 1 && !memcmp(header, "RANK01\0", 8)
        && header[1] && header[1] <= UINT32_MAX && header[1] <= SIZE_MAX / 24 && !header[2]) {
        double *rows = malloc(24 * (size_t)header[1]);
        if (!rows) status = RANK_MEMORY;
        else if (fread(rows, 24, (size_t)header[1], file) == header[1] && fgetc(file) == EOF && !ferror(file))
            status = rank_audit_buffer(rows, (size_t)header[1], shard_rows, out);
        free(rows);
    }
    fclose(file);
    return status;
}
