#include "kde.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

static int cmp_double(const void *a, const void *b) {
    double x = *(const double *)a;
    double y = *(const double *)b;
    return (x > y) - (x < y);
}

int kde_audit_buffer(const double *rows, size_t n, size_t grid_size, double bw_scale, kde_result_t *out) {
    if (!rows || !out || n == 0 || grid_size < KDE_MIN_GRID || grid_size > KDE_MAX_GRID) return -1;
    if (!isfinite(bw_scale) || bw_scale < 0.1 || bw_scale > 10.0) return -1;

    double dens[64];
    memset(dens, 0, sizeof(dens));

    double *xs = (double *)malloc(n * sizeof(double));
    if (!xs) return -2;

    double W = 0.0, sx = 0.0, sx2 = 0.0;
    size_t pos = 0;
    for (size_t i = 0; i < n; ++i) {
        double x = rows[2 * i];
        double w = rows[2 * i + 1];
        if (!isfinite(x) || !isfinite(w) || w < 0.0) {
            free(xs);
            return -1;
        }
        if (w > 0.0) {
            xs[pos++] = x;
            W += w;
            sx += w * x;
            sx2 += w * x * x;
        }
    }
    if (pos == 0 || W <= 0.0) {
        free(xs);
        return -1;
    }

    double mu = sx / W;
    double var = sx2 / W - mu * mu;
    double sigma = sqrt(var > 0.0 ? var : 0.0);
    qsort(xs, pos, sizeof(double), cmp_double);
    double q25 = xs[pos / 4];
    double q75 = xs[(3 * pos) / 4];
    double iqr = q75 - q25;
    double s_rob = (iqr > 0.0 && iqr / 1.349 < sigma) ? (iqr / 1.349) : sigma;
    double h = bw_scale * 0.9 * s_rob * pow(W, -0.2);

    double a = mu - 4.0 * sigma;
    double delta = (8.0 * sigma) / (double)(grid_size - 1);
    double norm = 1.0 / (W * h * sqrt(2.0 * M_PI));

    for (size_t j = 0; j < grid_size; ++j) {
        double tj = a + (double)j * delta;
        double acc = 0.0;
        for (size_t i = 0; i < n; ++i) {
            double w = rows[2 * i + 1];
            if (w == 0.0) continue;
            double z = (tj - rows[2 * i]) / h;
            acc += w * exp(-0.5 * z * z);
        }
        dens[j] = acc * norm;
    }

    double mass = 0.0, rough = 0.0, ent = 0.0;
    double max_d = -1.0;
    size_t best_j = 0;
    for (size_t j = 0; j < grid_size; ++j) {
        double c = (j == 0 || j + 1 == grid_size) ? 0.5 : 1.0;
        double f = dens[j];
        mass += c * delta * f;
        rough += c * delta * f * f;
        if (f > 0.0) ent -= c * delta * f * log(f);
        if (f > max_d) {
            max_d = f;
            best_j = j;
        }
    }

    memset(out, 0, sizeof(*out));
    out->n = (uint64_t)n;
    out->positive = (uint64_t)pos;
    out->n_eff = W;
    out->mean = mu;
    out->std = sigma;
    out->iqr = iqr;
    out->bandwidth = h;
    out->grid_mass = mass;
    out->roughness = sigma * rough;
    out->has_entropies = 1;
    out->differential_entropy = ent;
    out->renyi2_entropy = -log(rough);
    out->mode_z = ((a + (double)best_j * delta) - mu) / sigma;
    out->peak_scaled_density = sigma * max_d;
    free(xs);
    return 0;
}

int kde_audit_file(const char *path, size_t grid_size, double bw_scale, kde_result_t *out) {
    if (!path || !out) return -1;
    FILE *fp = fopen(path, "rb");
    if (!fp) return -3;
    char hdr[24];
    if (fread(hdr, 1, 24, fp) != 24 || memcmp(hdr, "KDEST01\0", 8) != 0) {
        fclose(fp);
        return -1;
    }
    uint64_t n = 0, reserved = 0;
    memcpy(&n, hdr + 8, 8);
    memcpy(&reserved, hdr + 16, 8);
    if (n == 0 || reserved != 0) {
        fclose(fp);
        return -1;
    }
    double *buf = (double *)malloc((size_t)n * 2 * sizeof(double));
    if (!buf) {
        fclose(fp);
        return -2;
    }
    if (fread(buf, sizeof(double), (size_t)n * 2, fp) != (size_t)n * 2) {
        free(buf);
        fclose(fp);
        return -1;
    }
    fclose(fp);
    int rc = kde_audit_buffer(buf, (size_t)n, grid_size, bw_scale, out);
    free(buf);
    return rc;
}
