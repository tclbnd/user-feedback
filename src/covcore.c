#include "covcore.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

#define CV_WORK_CAP 16

struct CvAcc {
    int cols;
    int64_t count;
    double wsum;
    double w2sum;
    double *sum_wx;
    double *sum_wxx;
};

CvAcc *cv_acc_create(int cols) {
    if (cols <= 0) return NULL;
    CvAcc *acc = (CvAcc *)calloc(1, sizeof(CvAcc));
    if (!acc) return NULL;
    acc->cols = cols;
    acc->sum_wx = (double *)calloc((size_t)cols, sizeof(double));
    acc->sum_wxx = (double *)calloc((size_t)cols * (size_t)cols, sizeof(double));
    if (!acc->sum_wx || !acc->sum_wxx) {
        cv_acc_destroy(acc);
        return NULL;
    }
    return acc;
}

void cv_acc_destroy(CvAcc *acc) {
    if (!acc) return;
    free(acc->sum_wx);
    free(acc->sum_wxx);
    free(acc);
}

void cv_acc_push(CvAcc *acc, double w, const double *row) {
    if (!acc || !row || w <= 0.0) return;
    int d = acc->cols;
    acc->count += 1;
    acc->wsum += w;
    acc->w2sum += w * w;
    for (int i = 0; i < d; ++i) {
        double wi = w * row[i];
        acc->sum_wx[i] += wi;
        for (int j = 0; j < d; ++j) {
            acc->sum_wxx[(size_t)i * d + j] += wi * row[j];
        }
    }
}

int cv_acc_finalize(const CvAcc *acc, double *out_wsum, double *out_neff,
                    double *out_mean, double *out_cov) {
    if (!acc || acc->count <= 1 || acc->wsum <= 0.0 || acc->w2sum <= 0.0) {
        return -1;
    }
    int d = acc->cols;
    double W = acc->wsum;
    double denom = W - 1.0;
    if (denom <= 0.0) return -1;
    *out_wsum = W;
    *out_neff = (W * W) / acc->w2sum;
    for (int i = 0; i < d; ++i) {
        out_mean[i] = acc->sum_wx[i] / W;
    }
    for (int i = 0; i < d; ++i) {
        for (int j = 0; j < d; ++j) {
            double c = acc->sum_wxx[(size_t)i * d + j] - W * out_mean[i] * out_mean[j];
            out_cov[(size_t)i * d + j] = c / denom;
        }
    }
    return 0;
}

int cv_symmetric_eigs(int cols, const double *cov, double *out_min, double *out_max) {
    if (cols <= 0 || !cov || !out_min || !out_max) return -1;
    double a[CV_WORK_CAP * CV_WORK_CAP];
    for (int i = 0; i < cols; ++i) {
        for (int j = 0; j < cols; ++j) {
            a[i * cols + j] = 0.5 * (cov[(size_t)i * cols + j] + cov[(size_t)j * cols + i]);
        }
    }
    int max_iter = 60 * cols * cols;
    for (int it = 0; it < max_iter; ++it) {
        int p = 0, q = 1;
        double max_off = 0.0;
        for (int i = 0; i < cols; ++i) {
            for (int j = i + 1; j < cols; ++j) {
                double v = fabs(a[i * cols + j]);
                if (v > max_off) {
                    max_off = v;
                    p = i;
                    q = j;
                }
            }
        }
        if (max_off < 1e-13) break;
        double app = a[p * cols + p];
        double aqq = a[q * cols + q];
        double apq = a[p * cols + q];
        double tau = (aqq - app) / (2.0 * apq);
        double t = (tau >= 0.0 ? 1.0 : -1.0) / (fabs(tau) + sqrt(1.0 + tau * tau));
        double c = 1.0 / sqrt(1.0 + t * t);
        double s = t * c;
        for (int k = 0; k < cols; ++k) {
            if (k == p || k == q) continue;
            double akp = a[k * cols + p];
            double akq = a[k * cols + q];
            a[k * cols + p] = a[p * cols + k] = c * akp - s * akq;
            a[k * cols + q] = a[q * cols + k] = s * akp + c * akq;
        }
        a[p * cols + p] = c * c * app - 2.0 * s * c * apq + s * s * aqq;
        a[q * cols + q] = s * s * app + 2.0 * s * c * apq + c * c * aqq;
        a[p * cols + q] = a[q * cols + p] = 0.0;
    }
    double mn = a[0], mx = a[0];
    for (int i = 1; i < cols; ++i) {
        double v = a[i * cols + i];
        if (v < mn) mn = v;
        if (v > mx) mx = v;
    }
    *out_min = mn;
    *out_max = mx;
    return 0;
}

int cv_mahalanobis_sq(int cols, const double *mean, const double *cov,
                      int nq, const double *queries, double *out_d2) {
    if (cols <= 0 || !mean || !cov || nq < 0 || (!queries && nq > 0) || !out_d2) return -1;
    double L[CV_WORK_CAP * CV_WORK_CAP];
    memset(L, 0, sizeof(L));
    for (int i = 0; i < cols; ++i) {
        for (int j = 0; j <= i; ++j) {
            double sum = 0.5 * (cov[(size_t)i * cols + j] + cov[(size_t)j * cols + i]);
            if (i == j) sum += 1e-6;
            for (int k = 0; k < j; ++k) {
                sum -= L[i * cols + k] * L[j * cols + k];
            }
            if (i == j) {
                if (sum <= 0.0) return -2;
                L[i * cols + j] = sqrt(sum);
            } else {
                L[i * cols + j] = sum / L[j * cols + j];
            }
        }
    }
    double y[CV_WORK_CAP];
    for (int q = 0; q < nq; ++q) {
        const double *qv = queries + (size_t)q * cols;
        double acc = 0.0;
        for (int i = 0; i < cols; ++i) {
            double s = qv[i] - mean[i];
            for (int k = 0; k < i; ++k) {
                s -= L[i * cols + k] * y[k];
            }
            y[i] = s / L[i * cols + i];
            acc += y[i] * y[i];
        }
        out_d2[q] = acc;
    }
    return 0;
}
