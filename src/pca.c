#include "pca.h"
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Cyclic Jacobi eigensolver for a real symmetric p x p matrix (p <= PCA_MAX_FEATURES).
 * Uses overflow-safe rotation parameters and a relative off-diagonal stop test. */
static void jacobi_eig(double *a, size_t p, double *eigs) {
    for (int sweep = 0; sweep < 120; ++sweep) {
        double max_off = 0.0;
        for (size_t i = 0; i < p; ++i) {
            for (size_t j = i + 1; j < p; ++j) {
                double aij = a[i * p + j];
                double off = fabs(aij);
                if (off > max_off) max_off = off;
                if (aij == 0.0) continue;
                double aii = a[i * p + i];
                double ajj = a[j * p + j];
                double tau = (ajj - aii) / (2.0 * aij);
                double t;
                if (tau >= 0.0) {
                    t = 1.0 / (tau + hypot(1.0, tau));
                } else {
                    t = -1.0 / (-tau + hypot(1.0, tau));
                }
                double c = 1.0 / hypot(1.0, t);
                double s = t * c;
                a[i * p + i] = aii - t * aij;
                a[j * p + j] = ajj + t * aij;
                a[i * p + j] = 0.0;
                a[j * p + i] = 0.0;
                for (size_t r = 0; r < p; ++r) {
                    if (r == i || r == j) continue;
                    double ari = a[r * p + i];
                    double arj = a[r * p + j];
                    double ni = c * ari - s * arj;
                    double nj = s * ari + c * arj;
                    a[r * p + i] = ni;
                    a[i * p + r] = ni;
                    a[r * p + j] = nj;
                    a[j * p + r] = nj;
                }
            }
        }
        double scale = 1.0;
        for (size_t i = 0; i < p; ++i) {
            double d = fabs(a[i * p + i]);
            if (d > scale) scale = d;
        }
        if (max_off <= 1e-14 * scale) break;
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

/* Return codes shared with the Python ctypes wrapper. */
#define PCA_OK 0
#define PCA_E_BADARG (-1)
#define PCA_E_ALLOC (-2)
#define PCA_E_OPEN (-3)
#define PCA_E_RANGE (-4)

#define PCA_CHUNK_DEFAULT 4096
#define PCA_CHUNK_MAX 65536
#define PCA_DEGEN_REL 1e-12
#define PCA_NEG_ROUNDOFF 1e-12

static uint64_t pca_load_le64(const unsigned char *p) {
    uint64_t v = 0;
    for (unsigned i = 0; i < 8; ++i) v |= (uint64_t)p[i] << (8u * i);
    return v;
}

/*
 * Stable weighted covariance accumulator.
 *
 * Raw second moments sxx/W - mu*mu lose all precision when the readings carry
 * a large fixed baseline (e.g. 1e9).  Instead the weighted Welford recurrence
 * accumulates the centered scatter directly from deviations around the running
 * weighted mean, so translations are removed without catastrophic cancellation.
 *
 * Weights are normalized by the largest positive weight seen so far; when a
 * larger weight arrives the running total and scatter are rescaled.  Hence the
 * result is invariant to the units/scale of the weight column and every
 * multiplicative factor stays bounded.  Feeding rows in arbitrary chunks or
 * orders yields the same accumulated statistics up to round-off.
 */
typedef struct {
    size_t p;
    uint64_t n_rows;
    uint64_t positive;
    int started;
    double w_total;                 /* sum of normalized weights */
    double w_max;                   /* largest raw positive weight seen */
    double anchor[PCA_MAX_FEATURES];/* per-feature reference (first positive row) */
    double mean[PCA_MAX_FEATURES];  /* running weighted mean of (x - anchor) */
    double scatter[PCA_MAX_FEATURES * PCA_MAX_FEATURES];
} pca_acc_t;

static void pca_acc_init(pca_acc_t *acc, size_t p) {
    memset(acc, 0, sizeof(*acc));
    acc->p = p;
}

/* Validates and absorbs one contiguous block of rows (stride == p + 1). */
static int pca_acc_add(pca_acc_t *acc, const double *rows, size_t n_rows) {
    const size_t p = acc->p;
    const size_t stride = p + 1;
    for (size_t i = 0; i < n_rows; ++i) {
        const double *row = rows + i * stride;
        double w = row[p];
        if (!isfinite(w) || w < 0.0) return PCA_E_BADARG;
        for (size_t j = 0; j < p; ++j) {
            if (!isfinite(row[j])) return PCA_E_BADARG;
        }
        acc->n_rows++;
        if (w == 0.0) continue; /* zero-weight records are ignored completely */
        acc->positive++;

        if (!acc->started) {
            acc->started = 1;
            acc->w_max = w;
            acc->w_total = 1.0; /* q = w / w_max == 1 for the first row */
            /* Anchor every feature at this row: the accumulated coordinates are
             * x - anchor, whose spread is the real signal even under a huge
             * common baseline (and the covariance is translation invariant). */
            for (size_t j = 0; j < p; ++j) acc->anchor[j] = row[j];
            for (size_t j = 0; j < p; ++j) acc->mean[j] = 0.0;
            continue;
        }

        if (w > acc->w_max) {
            double factor = acc->w_max / w;
            acc->w_total *= factor;
            for (size_t t = 0; t < p * p; ++t) acc->scatter[t] *= factor;
            acc->w_max = w;
        }

        double y[PCA_MAX_FEATURES];
        for (size_t j = 0; j < p; ++j) y[j] = row[j] - acc->anchor[j];

        double q = w / acc->w_max; /* 0 < q <= 1 */
        double w_new = acc->w_total + q;
        double alpha = q / w_new;

        double delta[PCA_MAX_FEATURES];
        for (size_t j = 0; j < p; ++j) delta[j] = y[j] - acc->mean[j];
        for (size_t j = 0; j < p; ++j) acc->mean[j] += alpha * delta[j];
        for (size_t a = 0; a < p; ++a) {
            double da = delta[a];
            for (size_t b = 0; b < p; ++b) {
                double dnew = y[b] - acc->mean[b];
                acc->scatter[a * p + b] += q * da * dnew;
            }
        }
        acc->w_total = w_new;
    }
    return PCA_OK;
}

/* Finalize covariance, eigenspectrum and all report fields. */
static int pca_acc_finish(const pca_acc_t *acc, size_t k, pca_result_t *out) {
    const size_t p = acc->p;
    if (k == 0 || k > p) return PCA_E_BADARG;
    if (!acc->started || acc->positive == 0 ||
        !(acc->w_total > 0.0) || !isfinite(acc->w_total)) {
        return PCA_E_BADARG;
    }

    double cov[PCA_MAX_FEATURES * PCA_MAX_FEATURES];
    for (size_t a = 0; a < p; ++a) {
        for (size_t b = 0; b < p; ++b) {
            /* Average the two symmetric updates to remove round-off asymmetry. */
            double sym = 0.5 * (acc->scatter[a * p + b] + acc->scatter[b * p + a]);
            double v = sym / acc->w_total;
            if (!isfinite(v)) return PCA_E_RANGE;
            cov[a * p + b] = v;
        }
    }

    double eigs[PCA_MAX_FEATURES];
    jacobi_eig(cov, p, eigs);

    /* The covariance is positive semidefinite up to rounding; clamp only
     * round-off-sized negative eigenvalues to zero.  Anything larger signals
     * an overflow/scale problem and is reported as a range error. */
    double neg_tol = PCA_NEG_ROUNDOFF * (eigs[0] > 0.0 ? eigs[0] : 1.0);
    for (size_t j = 0; j < p; ++j) {
        if (eigs[j] < 0.0) {
            if (eigs[j] >= -neg_tol) eigs[j] = 0.0;
            else return PCA_E_RANGE;
        }
    }
    for (size_t i = 0; i < p; ++i) {
        for (size_t j = i + 1; j < p; ++j) {
            if (eigs[j] > eigs[i]) {
                double tmp = eigs[i];
                eigs[i] = eigs[j];
                eigs[j] = tmp;
            }
        }
    }

    double tr = 0.0;
    for (size_t j = 0; j < p; ++j) {
        if (!isfinite(eigs[j])) return PCA_E_RANGE;
        tr += eigs[j];
    }
    if (!isfinite(tr)) return PCA_E_RANGE;

    /* Degenerate zero spectrum: every dimensionless field is defined as zero
     * and the condition number is absent (null on the Python side). */
    if (tr <= 0.0) {
        memset(out, 0, sizeof(*out));
        out->n = acc->n_rows;
        out->features = (uint64_t)p;
        out->k = (uint64_t)k;
        out->positive = acc->positive;
        return PCA_OK;
    }

    double ratios[PCA_MAX_FEATURES];
    double head = 0.0;
    double recon = 0.0;
    double ent = 0.0;
    double r2sum = 0.0;
    for (size_t j = 0; j < p; ++j) {
        double r = eigs[j] / tr;
        if (!isfinite(r)) return PCA_E_RANGE;
        ratios[j] = r;
        r2sum += r * r;
        if (j < k) head += eigs[j];
        else recon += eigs[j];
        if (r > 0.0) ent -= r * log(r);
    }

    memset(out, 0, sizeof(*out));
    out->n = acc->n_rows;
    out->features = (uint64_t)p;
    out->k = (uint64_t)k;
    out->positive = acc->positive;
    out->total_variance = tr;
    for (size_t j = 0; j < p; ++j) {
        out->eigenvalues[j] = eigs[j];
        out->explained_ratio[j] = ratios[j];
    }
    out->cumulative_k = head / tr;
    out->reconstruction_mse = recon;
    out->effective_rank = (r2sum > 0.0) ? (1.0 / r2sum) : 0.0;
    out->spectral_entropy = ent;

    /* Rank-deficient / ill-conditioned spectra (including exact collinearity,
     * constant columns and a single positive-weight sample) report no finite
     * condition number once lambda_p <= 1e-12 * lambda_1. */
    if (eigs[p - 1] > PCA_DEGEN_REL * eigs[0]) {
        double cond = eigs[0] / eigs[p - 1];
        if (!isfinite(cond)) return PCA_E_RANGE;
        out->has_condition = 1;
        out->condition_number = cond;
    }

    if (!isfinite(out->total_variance) || !isfinite(out->cumulative_k) ||
        !isfinite(out->reconstruction_mse) || !isfinite(out->effective_rank) ||
        !isfinite(out->spectral_entropy)) {
        return PCA_E_RANGE;
    }
    for (size_t j = 0; j < p; ++j) {
        if (!isfinite(out->eigenvalues[j]) || !isfinite(out->explained_ratio[j])) {
            return PCA_E_RANGE;
        }
    }
    return PCA_OK;
}

int pca_audit_buffer(const double *rows, size_t n, size_t p, size_t k, pca_result_t *out) {
    if (rows == NULL || out == NULL) return PCA_E_BADARG;
    if (n == 0 || p == 0 || p > PCA_MAX_FEATURES || k == 0 || k > p) return PCA_E_BADARG;

    pca_acc_t acc;
    pca_acc_init(&acc, p);
    int rc = pca_acc_add(&acc, rows, n);
    if (rc != PCA_OK) return rc;
    return pca_acc_finish(&acc, k, out);
}

int pca_audit_file_ex(const char *path, size_t k, size_t chunk_rows, pca_result_t *out) {
    if (path == NULL || out == NULL || k == 0) return PCA_E_BADARG;

    FILE *fp = fopen(path, "rb");
    if (fp == NULL) return PCA_E_OPEN;
    (void)setvbuf(fp, NULL, _IOFBF, 1u << 20);

    unsigned char hdr[24];
    if (fread(hdr, 1, sizeof(hdr), fp) != sizeof(hdr) ||
        memcmp(hdr, "PCAST01\0", 8) != 0) {
        fclose(fp);
        return PCA_E_BADARG;
    }
    uint64_t n = pca_load_le64(hdr + 8);
    uint64_t p64 = pca_load_le64(hdr + 16);
    if (n == 0 || p64 == 0 || p64 > PCA_MAX_FEATURES) {
        fclose(fp);
        return PCA_E_BADARG;
    }
    size_t p = (size_t)p64;
    if (k > p) {
        fclose(fp);
        return PCA_E_BADARG;
    }

    /* Reject truncated files and trailing extra bytes via the exact size. */
    size_t stride = p + 1;
    uint64_t row_bytes = (uint64_t)stride * (uint64_t)sizeof(double);
    if (n > UINT64_MAX / row_bytes) {
        fclose(fp);
        return PCA_E_BADARG;
    }
    uint64_t data_bytes = n * row_bytes;
    if (data_bytes > UINT64_MAX - 24u) {
        fclose(fp);
        return PCA_E_BADARG;
    }
    uint64_t expected_size = 24u + data_bytes;

    if (fseek(fp, 0, SEEK_END) != 0) {
        fclose(fp);
        return PCA_E_BADARG;
    }
    long file_long = ftell(fp);
    if (file_long < 0 || (uint64_t)file_long != expected_size) {
        fclose(fp);
        return PCA_E_BADARG;
    }
    if (fseek(fp, 24, SEEK_SET) != 0) {
        fclose(fp);
        return PCA_E_BADARG;
    }

    size_t cr = chunk_rows;
    if (cr == 0 || cr > PCA_CHUNK_MAX) cr = PCA_CHUNK_DEFAULT;
    size_t chunk_doubles = cr * stride;
    double *chunk = (double *)malloc(chunk_doubles * sizeof(double));
    if (chunk == NULL) {
        fclose(fp);
        return PCA_E_ALLOC;
    }

    pca_acc_t acc;
    pca_acc_init(&acc, p);
    uint64_t remaining = n;
    int rc = PCA_OK;
    while (remaining > 0) {
        size_t want = (remaining < (uint64_t)cr) ? (size_t)remaining : cr;
        size_t need = want * stride;
        if (fread(chunk, sizeof(double), need, fp) != need) {
            rc = PCA_E_BADARG;
            break;
        }
        rc = pca_acc_add(&acc, chunk, want);
        if (rc != PCA_OK) break;
        remaining -= (uint64_t)want;
    }

    free(chunk);
    fclose(fp);
    if (rc != PCA_OK) return rc;
    return pca_acc_finish(&acc, k, out);
}

int pca_audit_file(const char *path, size_t k, pca_result_t *out) {
    return pca_audit_file_ex(path, k, PCA_CHUNK_DEFAULT, out);
}
