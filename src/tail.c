#include "tail.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { double x, w; } Row;

static int compare(const void *a, const void *b) {
    double x = ((const Row *)a)->x, y = ((const Row *)b)->x;
    return (x > y) - (x < y);
}

static double quantile(const Row *rows, size_t n, double total, double p) {
    double mass = 0, previous = 0;
    for (size_t i = 0; i < n; ++i) {
        double midpoint = (mass + rows[i].w / 2) / total;
        if (p <= midpoint) {
            if (!i) return rows[0].x;
            double fraction = (p - previous) / (midpoint - previous);
            return rows[i-1].x + fraction * (rows[i].x - rows[i-1].x);
        }
        previous = midpoint;
        mass += rows[i].w;
    }
    return rows[n-1].x;
}

int tail_audit_buffer(const double *flat, size_t n, double alpha, size_t shard, tail_result_t *out) {
    if (!flat || !out || !shard || !(alpha > 0 && alpha < 0.5) || !n || n > SIZE_MAX / sizeof(Row)) return -1;
    Row *rows = malloc(n * sizeof(*rows));
    if (!rows) return -2;
    *out = (tail_result_t){.n = n};
    size_t positive = 0;
    double total = 0, sum = 0, squares = 0;
    int status = -1;
    for (size_t i = 0; i < n; ++i) {
        double x = flat[2*i], w = flat[2*i+1];
        if (!isfinite(x) || !isfinite(w) || w < 0) goto done;
        if (!w) continue;
        rows[positive++] = (Row){x, w};
        total += w;
        sum += w * x;
        squares += w * x * x;
    }
    if (!positive || !isfinite(total)) goto done;
    qsort(rows, positive, sizeof(*rows), compare);
    out->positive = positive;
    out->q_low = quantile(rows, positive, total, alpha);
    out->median = quantile(rows, positive, total, 0.5);
    out->q_high = quantile(rows, positive, total, 1 - alpha);
    out->lower_cvar = rows[0].x;
    out->upper_cvar = rows[positive-1].x;
    out->trimmed_mean = sum / total;
    out->winsor_std = sqrt(fmax(0, squares / total - out->trimmed_mean * out->trimmed_mean));
    status = 0;
done:
    free(rows);
    return status;
}

int tail_audit_file(const char *path, double alpha, size_t shard, tail_result_t *out) {
    FILE *file = path ? fopen(path, "rb") : NULL;
    if (!file) return -3;
    uint64_t header[3];
    double *rows = NULL;
    int status = -1;
    if (fread(header, sizeof header, 1, file) == 1 && !memcmp(header, "TAIL01\0\0", 8) &&
        !header[2] && header[1] <= SIZE_MAX / 16 && fseek(file, 0, SEEK_END) == 0) {
        long size = ftell(file);
        size_t n = (size_t)header[1];
        if (size >= 24 && (uint64_t)(size - 24) == 16 * n && fseek(file, 24, SEEK_SET) == 0) {
            rows = malloc(16 * n);
            if (rows && fread(rows, 16, n, file) == n) status = tail_audit_buffer(rows, n, alpha, shard, out);
        }
    }
    free(rows);
    fclose(file);
    return status;
}
