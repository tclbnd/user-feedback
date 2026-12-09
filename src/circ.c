#include "circ.h"
#include <complex.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
int circ_audit_buffer(const double *rows, size_t n, double offset, size_t shard, circ_result *out) {
    if (!rows || !out || !isfinite(offset) || !shard || n > SIZE_MAX / 16) return -1;
    double w = 0;
    double complex first = 0, second = 0;
    size_t positive = 0;
    for (size_t i = 0; i < n; ++i) {
        double x = rows[2*i], weight = rows[2*i+1];
        if (!isfinite(x) || !isfinite(weight) || weight < 0) return -1;
        if (!weight) continue;
        ++positive;
        w += weight;
        first += weight * cexp(I * x);
        second += weight * cexp(2 * I * x);
    }
    if (!w) return -1;
    double r = fmin(1, cabs(first) / w);
    *out = (circ_result){
        .n = n, .positive = positive, .has_mean = r > 0, .R_bar = r, .V = 1 - r,
        .mean_angle = remainder(carg(first) + offset, 2 * 0x1.921fb54442d18p+1),
        .s_circ = r ? sqrt(-2 * log(r)) : 0, .R2_bar = fmin(1, cabs(second) / w),
        .skewness = cimag(second) / w, .kurtosis = creal(second) / w,
    };
    return 0;
}
int circ_audit_file(const char *path, double offset, size_t shard, circ_result *out) {
    FILE *file = path ? fopen(path, "rb") : NULL;
    if (!file) return -3;
    uint64_t header[3];
    double *rows = NULL;
    int status = -2;
    long size = fseek(file, 0, SEEK_END) == 0 ? ftell(file) : -1;
    rewind(file);
    if (size >= 24 && fread(header, sizeof header, 1, file) == 1 && !memcmp(header, "CIRC01\0\0", 8) &&
        !header[2] && (size - 24) % 16 == 0 && header[1] == (uint64_t)(size - 24) / 16) {
        rows = malloc((size_t)(size - 24));
        if (rows && fread(rows, 16, header[1], file) == header[1])
            status = circ_audit_buffer(rows, header[1], offset, shard, out);
    }
    free(rows);
    fclose(file);
    return status;
}
