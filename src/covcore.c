#include "covcore.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/*
 * Weighted covariance accumulator.
 *
 * Moments are accumulated around a per-accumulator shift (the first row
 * seen), so a large constant offset in the features never triggers
 * catastrophic cancellation.  The unbiased reliability-weight denominator
 * W - sum(w^2)/W makes the result invariant under a global rescaling of
 * the weights.  Accumulators merge exactly, so any shard count yields the
 * same result (up to floating-point rounding).
 */
struct CvAcc {
    int cols;
    int64_t count;
    int has_shift;
    double wsum;
    double w2sum;
    double *shift;
    double *sum_wx;
    double *sum_wxx;
};

CvAcc *cv_acc_create(int cols) {
    if (cols <= 0) return NULL;
    CvAcc *acc = (CvAcc *)calloc(1, sizeof(CvAcc));
    if (!acc) return NULL;
    acc->cols = cols;
    acc->shift = (double *)calloc((size_t)cols, sizeof(double));
    acc->sum_wx = (double *)calloc((size_t)cols, sizeof(double));
    acc->sum_wxx = (double *)calloc((size_t)cols * (size_t)cols, sizeof(double));
    if (!acc->shift || !acc->sum_wx || !acc->sum_wxx) {
        cv_acc_destroy(acc);
        return NULL;
    }
    return acc;
}

void cv_acc_destroy(CvAcc *acc) {
    if (!acc) return;
    free(acc->shift);
    free(acc->sum_wx);
    free(acc->sum_wxx);
    free(acc);
}

void cv_acc_push(CvAcc *acc, double w, const double *row) {
    if (!acc || !row || !(w > 0.0)) return;
    int d = acc->cols;
    if (!acc->has_shift) {
        for (int i = 0; i < d; ++i) acc->shift[i] = row[i];
        acc->has_shift = 1;
    }
    acc->count += 1;
    acc->wsum += w;
    acc->w2sum += w * w;
    for (int i = 0; i < d; ++i) {
        double wi = w * (row[i] - acc->shift[i]);
        double *sxx = acc->sum_wxx + (size_t)i * (size_t)d;
        acc->sum_wx[i] += wi;
        for (int j = 0; j < d; ++j) {
            sxx[j] += wi * (row[j] - acc->shift[j]);
        }
    }
}

int cv_acc_merge(CvAcc *dst, const CvAcc *src) {
    if (!dst || !src || dst->cols != src->cols) return -1;
    if (src->count == 0) return 0;
    int d = dst->cols;
    if (dst->count == 0) {
        memcpy(dst->shift, src->shift, (size_t)d * sizeof(double));
        memcpy(dst->sum_wx, src->sum_wx, (size_t)d * sizeof(double));
        memcpy(dst->sum_wxx, src->sum_wxx, (size_t)d * (size_t)d * sizeof(double));
        dst->has_shift = src->has_shift;
        dst->count = src->count;
        dst->wsum = src->wsum;
        dst->w2sum = src->w2sum;
        return 0;
    }
    /* Re-express src moments (taken around src->shift) around dst->shift. */
    for (int i = 0; i < d; ++i) {
        double di = src->shift[i] - dst->shift[i];
        double sw = src->wsum;
        double *dxx = dst->sum_wxx + (size_t)i * (size_t)d;
        const double *sxx = src->sum_wxx + (size_t)i * (size_t)d;
        for (int j = 0; j < d; ++j) {
            double dj = src->shift[j] - dst->shift[j];
            dxx[j] += sxx[j] + di * src->sum_wx[j] + dj * src->sum_wx[i]
                      + sw * di * dj;
        }
        dst->sum_wx[i] += src->sum_wx[i] + sw * di;
    }
    dst->count += src->count;
    dst->wsum += src->wsum;
    dst->w2sum += src->w2sum;
    return 0;
}

int cv_acc_finalize(const CvAcc *acc, double *out_wsum, double *out_neff,
                    double *out_mean, double *out_cov) {
    if (!acc || acc->count <= 1 || !(acc->wsum > 0.0) || !(acc->w2sum > 0.0)) {
        return -1;
    }
    int d = acc->cols;
    double W = acc->wsum;
    /* Unbiased denominator for reliability weights: W - sum(w^2)/W. */
    double denom = W - acc->w2sum / W;
    if (!(denom > 0.0)) return -1;
    *out_wsum = W;
    *out_neff = (W * W) / acc->w2sum;
    for (int i = 0; i < d; ++i) {
        out_mean[i] = acc->shift[i] + acc->sum_wx[i] / W;
    }
    for (int i = 0; i < d; ++i) {
        double mi = acc->sum_wx[i] / W;
        for (int j = 0; j < d; ++j) {
            double mj = acc->sum_wx[j] / W;
            double c = acc->sum_wxx[(size_t)i * (size_t)d + j] - W * mi * mj;
            out_cov[(size_t)i * (size_t)d + j] = c / denom;
        }
    }
    return 0;
}

int cv_symmetric_eigs(int cols, const double *cov, double *out_min, double *out_max) {
    if (cols <= 0 || !cov || !out_min || !out_max) return -1;
    size_t d = (size_t)cols;
    double *a = (double *)malloc(d * d * sizeof(double));
    if (!a) return -1;
    double scale = 0.0;
    for (size_t i = 0; i < d; ++i) {
        for (size_t j = 0; j < d; ++j) {
            a[i * d + j] = 0.5 * (cov[i * d + j] + cov[j * d + i]);
        }
        double v = fabs(a[i * d + i]);
        if (v > scale) scale = v;
    }
    double tol = 1e-13 * (scale > 0.0 ? scale : 1.0);
    long max_iter = 60L * cols * cols;
    for (long it = 0; it < max_iter; ++it) {
        size_t p = 0, q = d > 1 ? 1 : 0;
        double max_off = 0.0;
        for (size_t i = 0; i < d; ++i) {
            for (size_t j = i + 1; j < d; ++j) {
                double v = fabs(a[i * d + j]);
                if (v > max_off) {
                    max_off = v;
                    p = i;
                    q = j;
                }
            }
        }
        if (max_off < tol || p == q) break;
        double app = a[p * d + p];
        double aqq = a[q * d + q];
        double apq = a[p * d + q];
        double tau = (aqq - app) / (2.0 * apq);
        double t = (tau >= 0.0 ? 1.0 : -1.0) / (fabs(tau) + sqrt(1.0 + tau * tau));
        double c = 1.0 / sqrt(1.0 + t * t);
        double s = t * c;
        for (size_t k = 0; k < d; ++k) {
            if (k == p || k == q) continue;
            double akp = a[k * d + p];
            double akq = a[k * d + q];
            a[k * d + p] = a[p * d + k] = c * akp - s * akq;
            a[k * d + q] = a[q * d + k] = s * akp + c * akq;
        }
        a[p * d + p] = c * c * app - 2.0 * s * c * apq + s * s * aqq;
        a[q * d + q] = s * s * app + 2.0 * s * c * apq + c * c * aqq;
        a[p * d + q] = a[q * d + p] = 0.0;
    }
    double mn = a[0], mx = a[0];
    for (size_t i = 1; i < d; ++i) {
        double v = a[i * d + i];
        if (v < mn) mn = v;
        if (v > mx) mx = v;
    }
    free(a);
    *out_min = mn;
    *out_max = mx;
    return 0;
}

int cv_mahalanobis_sq(int cols, const double *mean, const double *cov,
                      int nq, const double *queries, double *out_d2) {
    if (cols <= 0 || !mean || !cov || nq < 0 || (!queries && nq > 0) || !out_d2) return -1;
    size_t d = (size_t)cols;
    double *L = (double *)calloc(d * d, sizeof(double));
    double *y = (double *)malloc(d * sizeof(double));
    if (!L || !y) {
        free(L);
        free(y);
        return -1;
    }
    /* Ridge scaled by the average variance keeps the distance invariant
     * under a common rescaling of features and queries. */
    double trace = 0.0;
    for (size_t i = 0; i < d; ++i) trace += 0.5 * (cov[i * d + i] + cov[i * d + i]);
    double ridge = 1e-10 * (trace > 0.0 ? trace / (double)d : 1.0);
    for (size_t i = 0; i < d; ++i) {
        for (size_t j = 0; j <= i; ++j) {
            double sum = 0.5 * (cov[i * d + j] + cov[j * d + i]);
            if (i == j) sum += ridge;
            for (size_t k = 0; k < j; ++k) {
                sum -= L[i * d + k] * L[j * d + k];
            }
            if (i == j) {
                if (!(sum > 0.0)) {
                    free(L);
                    free(y);
                    return -2;
                }
                L[i * d + j] = sqrt(sum);
            } else {
                L[i * d + j] = sum / L[j * d + j];
            }
        }
    }
    for (int q = 0; q < nq; ++q) {
        const double *qv = queries + (size_t)q * d;
        double acc = 0.0;
        for (size_t i = 0; i < d; ++i) {
            double s = qv[i] - mean[i];
            for (size_t k = 0; k < i; ++k) {
                s -= L[i * d + k] * y[k];
            }
            y[i] = s / L[i * d + i];
            acc += y[i] * y[i];
        }
        out_d2[q] = acc;
    }
    free(L);
    free(y);
    return 0;
}

/* ------------------------------------------------------------------ */
/* Streaming CVMAT001 file routines                                    */
/* ------------------------------------------------------------------ */

#define CV_MAGIC "CVMAT001"
#define CV_MAX_COLS 4096
#define CV_CHUNK_RECS 4096

static int cv_read_header(FILE *fh, int64_t *out_rows, int64_t *out_cols) {
    unsigned char hdr[24];
    if (fread(hdr, 1, sizeof(hdr), fh) != sizeof(hdr)) return -1;
    if (memcmp(hdr, CV_MAGIC, 8) != 0) return -1;
    uint64_t r = 0, c = 0;
    for (int k = 0; k < 8; ++k) {
        r |= (uint64_t)hdr[8 + k] << (8 * k);
        c |= (uint64_t)hdr[16 + k] << (8 * k);
    }
    *out_rows = (int64_t)r;
    *out_cols = (int64_t)c;
    return 0;
}

int cv_file_cov(const char *path, int shards, double *out_wsum, double *out_neff,
                double *out_mean, double *out_cov) {
    if (!path || !out_wsum || !out_neff || !out_mean || !out_cov) return -1;
    FILE *fh = fopen(path, "rb");
    if (!fh) return -1;
    int64_t rows = 0, cols = 0;
    int rc = -1;
    CvAcc *total = NULL;
    double *buf = NULL;
    if (cv_read_header(fh, &rows, &cols) != 0) goto done;
    if (rows <= 0 || cols <= 0 || cols > CV_MAX_COLS) goto done;
    if (shards < 1) shards = 1;
    if ((int64_t)shards > rows) shards = (int)rows;
    total = cv_acc_create((int)cols);
    if (!total) goto done;
    size_t rec = (size_t)cols + 1;
    buf = (double *)malloc((size_t)CV_CHUNK_RECS * rec * sizeof(double));
    if (!buf) goto done;
    for (int s = 0; s < shards; ++s) {
        int64_t lo = (int64_t)s * rows / shards;
        int64_t hi = (int64_t)(s + 1) * rows / shards;
        int64_t remaining = hi - lo;
        CvAcc *part = cv_acc_create((int)cols);
        if (!part) goto done;
        int ok = 1;
        while (remaining > 0) {
            size_t want = remaining < CV_CHUNK_RECS ? (size_t)remaining
                                                    : (size_t)CV_CHUNK_RECS;
            size_t got = fread(buf, rec * sizeof(double), want, fh);
            if (got != want) {
                ok = 0;
                break;
            }
            for (size_t k = 0; k < got; ++k) {
                const double *rp = buf + k * rec;
                cv_acc_push(part, rp[0], rp + 1);
            }
            remaining -= (int64_t)got;
        }
        if (ok) ok = (cv_acc_merge(total, part) == 0);
        cv_acc_destroy(part);
        if (!ok) goto done;
    }
    rc = cv_acc_finalize(total, out_wsum, out_neff, out_mean, out_cov);
done:
    free(buf);
    cv_acc_destroy(total);
    fclose(fh);
    return rc;
}

typedef struct {
    double v;
    int64_t idx;
} CvRankItem;

static int cv_rank_item_cmp(const void *pa, const void *pb) {
    double a = ((const CvRankItem *)pa)->v;
    double b = ((const CvRankItem *)pb)->v;
    return (a > b) - (a < b);
}

/* Assign midranks (average ranks for ties); returns the number of tie groups. */
static int64_t cv_assign_midranks(CvRankItem *items, double *ranks, int64_t n) {
    qsort(items, (size_t)n, sizeof(CvRankItem), cv_rank_item_cmp);
    int64_t ties = 0;
    int64_t i = 0;
    while (i < n) {
        int64_t j = i + 1;
        while (j < n && items[j].v == items[i].v) ++j;
        double mid = 0.5 * (double)(i + j - 1);
        for (int64_t k = i; k < j; ++k) ranks[items[k].idx] = mid;
        if (j - i >= 2) ++ties;
        i = j;
    }
    return ties;
}

int cv_file_spearman(const char *path, int col_a, int col_b, double *out_rho,
                     int64_t *out_ties_a, int64_t *out_ties_b) {
    if (!path || !out_rho || !out_ties_a || !out_ties_b) return -1;
    FILE *fh = fopen(path, "rb");
    if (!fh) return -1;
    int64_t rows = 0, cols = 0;
    int rc = -1;
    double *xa = NULL, *xb = NULL, *ra = NULL, *rb = NULL, *buf = NULL;
    CvRankItem *items = NULL;
    if (cv_read_header(fh, &rows, &cols) != 0) goto done;
    if (rows <= 0 || cols <= 0 || cols > CV_MAX_COLS) goto done;
    if (col_a < 0 || col_a >= cols || col_b < 0 || col_b >= cols) goto done;
    size_t n = (size_t)rows;
    size_t rec = (size_t)cols + 1;
    xa = (double *)malloc(n * sizeof(double));
    xb = (double *)malloc(n * sizeof(double));
    ra = (double *)malloc(n * sizeof(double));
    rb = (double *)malloc(n * sizeof(double));
    items = (CvRankItem *)malloc(n * sizeof(CvRankItem));
    buf = (double *)malloc((size_t)CV_CHUNK_RECS * rec * sizeof(double));
    if (!xa || !xb || !ra || !rb || !items || !buf) goto done;
    {
        int64_t remaining = rows;
        size_t pos = 0;
        while (remaining > 0) {
            size_t want = remaining < CV_CHUNK_RECS ? (size_t)remaining
                                                    : (size_t)CV_CHUNK_RECS;
            size_t got = fread(buf, rec * sizeof(double), want, fh);
            if (got != want) goto done;
            for (size_t k = 0; k < got; ++k) {
                const double *rp = buf + k * rec;
                xa[pos] = rp[1 + (size_t)col_a];
                xb[pos] = rp[1 + (size_t)col_b];
                ++pos;
            }
            remaining -= (int64_t)got;
        }
    }
    for (size_t k = 0; k < n; ++k) {
        items[k].v = xa[k];
        items[k].idx = (int64_t)k;
    }
    *out_ties_a = cv_assign_midranks(items, ra, (int64_t)n);
    for (size_t k = 0; k < n; ++k) {
        items[k].v = xb[k];
        items[k].idx = (int64_t)k;
    }
    *out_ties_b = cv_assign_midranks(items, rb, (int64_t)n);
    /* Spearman rho with midranks = Pearson correlation of the ranks. */
    {
        double sa = 0.0, sb = 0.0, saa = 0.0, sbb = 0.0, sab = 0.0;
        for (size_t k = 0; k < n; ++k) {
            double u = ra[k], v = rb[k];
            sa += u;
            sb += v;
            saa += u * u;
            sbb += v * v;
            sab += u * v;
        }
        double dn = (double)n;
        double num = sab - sa * sb / dn;
        double va = saa - sa * sa / dn;
        double vb = sbb - sb * sb / dn;
        *out_rho = (va > 0.0 && vb > 0.0) ? num / sqrt(va * vb) : 0.0;
    }
    rc = 0;
done:
    free(xa);
    free(xb);
    free(ra);
    free(rb);
    free(items);
    free(buf);
    fclose(fh);
    return rc;
}
