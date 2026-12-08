/* statcore — weighted streaming statistics core (C11). */
#include "statcore.h"

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define SC_CHUNK 16384
#define SC_CLASS_CACHE 128

void sc_acc_init(sc_acc *a)
{
    a->n = 0;
    a->w = 0.0;
    a->w2 = 0.0;
    a->sum_wx = 0.0;
    a->sum_wxx = 0.0;
}

int sc_acc_push(sc_acc *a, double x, double w)
{
    if (!isfinite(x) || !isfinite(w) || !(w > 0.0)) {
        return -1;
    }
    a->sum_wx += w * x;
    a->sum_wxx += w * x * x;
    a->w += w;
    a->w2 += w * w;
    a->n += 1;
    return 0;
}

int sc_acc_stream(sc_acc *a, const double *xw, size_t rows)
{
    for (size_t i = 0; i < rows; i++) {
        if (sc_acc_push(a, xw[2 * i], xw[2 * i + 1]) != 0) {
            return -1;
        }
    }
    return 0;
}

int sc_acc_merge(const sc_acc *a, const sc_acc *b, sc_acc *out)
{
    out->n = a->n + b->n;
    out->w = a->w + b->w;
    out->w2 = a->w2 + b->w2;
    out->sum_wx = a->sum_wx + b->sum_wx;
    out->sum_wxx = a->sum_wxx + b->sum_wxx;
    return 0;
}

double sc_acc_mean(const sc_acc *a)
{
    return a->n > 0 ? a->sum_wx / a->w : NAN;
}

double sc_acc_neff(const sc_acc *a)
{
    return a->w2 > 0.0 ? (a->w * a->w) / a->w2 : 0.0;
}

double sc_acc_variance(const sc_acc *a)
{
    if (a->n < 2) {
        return NAN;
    }
    double centered = a->sum_wxx - a->sum_wx * a->sum_wx / a->w;
    double denom = a->w - 1.0;
    if (!(denom > 0.0)) {
        return NAN;
    }
    return centered / denom;
}

int sc_log_softmax(const double *z, size_t k, double *out)
{
    if (k == 0) {
        return -1;
    }
    double *cache = (double *)malloc(SC_CLASS_CACHE * sizeof(double));
    if (cache == NULL) {
        return -2;
    }
    double total = 0.0;
    for (size_t i = 0; i < k; i++) {
        cache[i] = exp(z[i]);
        total += cache[i];
    }
    for (size_t i = 0; i < k; i++) {
        out[i] = log(cache[i] / total);
    }
    free(cache);
    return 0;
}

static void sc_select(double *x, size_t n, size_t k)
{
    if (n == 0) {
        return;
    }
    long lo = 0;
    long hi = (long)n - 1;
    long target = (long)k;
    while (lo < hi) {
        double pivot = x[lo + (hi - lo) / 2];
        long i = lo;
        long j = hi;
        while (i <= j) {
            while (x[i] < pivot) {
                i++;
            }
            while (x[j] > pivot) {
                j--;
            }
            if (i <= j) {
                double t = x[i];
                x[i] = x[j];
                x[j] = t;
                i++;
                j--;
            }
        }
        if (target <= j) {
            hi = j;
        } else if (target >= i) {
            lo = i;
        } else {
            return;
        }
    }
}

static double sc_median(double *x, size_t n)
{
    if (n == 0) {
        return NAN;
    }
    if (n % 2 == 1) {
        sc_select(x, n, n / 2);
        return x[n / 2];
    }
    sc_select(x, n, n / 2);
    double hi = x[n / 2];
    sc_select(x, n / 2, n / 2 - 1);
    double lo = x[n / 2 - 1];
    return 0.5 * (lo + hi);
}

double sc_robust_scale(double *x, size_t n)
{
    if (n == 0) {
        return NAN;
    }
    double *work = (double *)malloc(n * sizeof(double));
    if (work == NULL) {
        return NAN;
    }
    memcpy(work, x, n * sizeof(double));
    double med = sc_median(work, n);
    for (size_t i = 0; i < n; i++) {
        work[i] = fabs(x[i] - med);
    }
    double mad = sc_median(work, n);
    free(work);
    return 1.4826 * mad;
}

static uint64_t sc_mix(uint64_t *state)
{
    uint64_t z = (*state += 0x9E3779B97F4A7C15ULL);
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}

static double sc_u01(uint64_t *state)
{
    return ((double)(sc_mix(state) >> 11) + 0.5) * (1.0 / 9007199254740992.0);
}

static void sc_put_u64(unsigned char *dst, unsigned long long v)
{
    for (int i = 0; i < 8; i++) {
        dst[i] = (unsigned char)((v >> (8 * i)) & 0xFF);
    }
}

int sc_gen_stream(const char *path, long long rows, unsigned long long seed,
                  double offset, double scale, double weight_scale)
{
    if (rows <= 0 || !(weight_scale > 0.0)) {
        return -1;
    }
    FILE *f = fopen(path, "wb");
    if (f == NULL) {
        return -2;
    }
    unsigned char head[SC_HEADER_BYTES];
    memcpy(head, SC_MAGIC, 8);
    sc_put_u64(head + 8, (unsigned long long)rows);
    if (fwrite(head, 1, SC_HEADER_BYTES, f) != SC_HEADER_BYTES) {
        fclose(f);
        return -2;
    }
    double *buf = (double *)malloc(2 * SC_CHUNK * sizeof(double));
    if (buf == NULL) {
        fclose(f);
        return -2;
    }
    uint64_t state = seed ? (uint64_t)seed : 1ULL;
    long long done = 0;
    while (done < rows) {
        long long want = rows - done;
        if (want > SC_CHUNK) {
            want = SC_CHUNK;
        }
        for (long long i = 0; i < want; i++) {
            double u1 = sc_u01(&state);
            double u2 = sc_u01(&state);
            double r = sqrt(-2.0 * log(u1));
            double g1 = r * cos(6.283185307179586 * u2);
            double g2 = r * sin(6.283185307179586 * u2);
            buf[2 * i] = offset + scale * g1;
            buf[2 * i + 1] = weight_scale * exp(0.6 * g2);
        }
        if (fwrite(buf, sizeof(double), (size_t)(2 * want), f) != (size_t)(2 * want)) {
            free(buf);
            fclose(f);
            return -2;
        }
        done += want;
    }
    free(buf);
    fclose(f);
    return 0;
}
