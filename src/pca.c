#include "pca.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void jacobi_eig(double *a, size_t p, double *eigs) {
    for (int sweep = 0; sweep < 40; ++sweep) {
        for (size_t i = 0; i < p; ++i) {
            for (size_t j = i + 1; j < p; ++j) {
                double aij = a[i * p + j];
                if (fabs(aij) < 1e-15) continue;
                double aii = a[i * p + i];
                double ajj = a[j * p + j];
                double tau = (ajj - aii) / (2.0 * aij);
                double t = (tau >= 0.0) ? (1.0 / (tau + sqrt(1.0 + tau * tau)))
                                        : (-1.0 / (-tau + sqrt(1.0 + tau * tau)));
                double c = 1.0 / sqrt(1.0 + t * t);
                double s = t * c;
                a[i * p + i] = aii - t * aij;
                a[j * p + j] = ajj + t * aij;
                a[i * p + j] = 0.0;
                a[j * p + i] = 0.0;
                for (size_t r = 0; r < p; ++r) {
                    if (r == i || r == j) continue;
                    double ari = a[r * p + i];
                    double arj = a[r * p + j];
                    a[r * p + i] = a[i * p + r] = c * ari - s * arj;
                    a[r * p + j] = a[j * p + r] = s * ari + c * arj;
                }
            }
        }
    }
    for (size_t i = 0; i < p; ++i) eigs[i] = a[i * p + i];
    for (size_t i = 0; i < p; ++i) {
        for (size_t j = i + 1; j < p; ++j) {
            if (eigs[j] > eigs[i]) {
                double tmp = eigs[i];
                eigs[i] = eigs[j];
                eigs[j] = tmp;
            }
        }
    }
}

int pca_audit_buffer(const double *rows, size_t n, size_t p, size_t k, pca_result_t *out) {
    if (!rows || !out || n == 0 || p == 0 || p > PCA_MAX_FEATURES || k == 0 || k > p) return -1;

    double sx[8];
    double sxx[64];
    memset(sx, 0, sizeof(sx));
    memset(sxx, 0, sizeof(sxx));

    double W = 0.0;
    uint64_t pos = 0;
    size_t stride = p + 1;

    for (size_t i = 0; i < n; ++i) {
        const double *row = rows + i * stride;
        double w = row[p];
        if (!isfinite(w) || w < 0.0) return -1;
        for (size_t j = 0; j < p; ++j) {
            if (!isfinite(row[j])) return -1;
        }
        if (w > 0.0) pos++;
        W += w;
        for (size_t a = 0; a < p; ++a) {
            sx[a] += w * row[a];
            for (size_t b = 0; b < p; ++b) {
                sxx[a * p + b] += w * row[a] * row[b];
            }
        }
    }

    if (pos == 0 || W <= 0.0) return -1;

    double cov[PCA_MAX_FEATURES * PCA_MAX_FEATURES];
    for (size_t a = 0; a < p; ++a) {
        double ma = sx[a] / W;
        for (size_t b = 0; b < p; ++b) {
            double mb = sx[b] / W;
            cov[a * p + b] = sxx[a * p + b] / W - ma * mb;
        }
    }

    double eigs[PCA_MAX_FEATURES];
    memset(eigs, 0, sizeof(eigs));
    jacobi_eig(cov, p, eigs);

    double tr = 0.0, sum_sq = 0.0;
    for (size_t j = 0; j < p; ++j) {
        tr += eigs[j];
        sum_sq += eigs[j] * eigs[j];
    }

    memset(out, 0, sizeof(*out));
    out->n = (uint64_t)n;
    out->features = (uint64_t)p;
    out->k = (uint64_t)k;
    out->positive = pos;
    out->total_variance = tr;

    double cum = 0.0, recon = 0.0, ent = 0.0;
    for (size_t j = 0; j < p; ++j) {
        out->eigenvalues[j] = eigs[j];
        double r = (tr > 0.0) ? (eigs[j] / tr) : 0.0;
        out->explained_ratio[j] = r;
        if (j < k) cum += r;
        else recon += eigs[j];
        if (r > 0.0) ent -= r * log(r);
    }
    out->cumulative_k = cum;
    out->reconstruction_mse = recon;
    out->effective_rank = (sum_sq > 0.0) ? ((tr * tr) / sum_sq) : 0.0;
    out->spectral_entropy = ent;
    if (eigs[p - 1] > 0.0) {
        out->has_condition = 1;
        out->condition_number = eigs[0] / eigs[p - 1];
    }
    return 0;
}

int pca_audit_file(const char *path, size_t k, pca_result_t *out) {
    if (!path || !out) return -1;
    FILE *fp = fopen(path, "rb");
    if (!fp) return -3;
    char hdr[24];
    if (fread(hdr, 1, 24, fp) != 24 || memcmp(hdr, "PCAST01\0", 8) != 0) {
        fclose(fp);
        return -1;
    }
    uint64_t n = 0, p = 0;
    memcpy(&n, hdr + 8, 8);
    memcpy(&p, hdr + 16, 8);
    if (n == 0 || p == 0 || p > PCA_MAX_FEATURES || k == 0 || k > p) {
        fclose(fp);
        return -1;
    }
    size_t count = (size_t)n * (size_t)(p + 1);
    double *buf = (double *)malloc(count * sizeof(double));
    if (!buf) {
        fclose(fp);
        return -2;
    }
    if (fread(buf, sizeof(double), count, fp) != count) {
        free(buf);
        fclose(fp);
        return -1;
    }
    fclose(fp);
    int rc = pca_audit_buffer(buf, (size_t)n, (size_t)p, k, out);
    free(buf);
    return rc;
}
