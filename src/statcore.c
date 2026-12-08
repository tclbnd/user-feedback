/* statcore — weighted streaming statistics core (C11). */
#include "statcore.h"

#include <math.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define SC_CHUNK 16384
#define SC_IO_CHUNK (64u * 1024u)

static double sc_decode_f64(const unsigned char *p)
{
    uint64_t bits = 0;
    for (int i = 0; i < 8; i++) {
        bits |= (uint64_t)p[i] << (8 * i);
    }
    double value;
    memcpy(&value, &bits, sizeof(value));
    return value;
}

static uint64_t sc_decode_u64(const unsigned char *p)
{
    uint64_t value = 0;
    for (int i = 0; i < 8; i++) {
        value |= (uint64_t)p[i] << (8 * i);
    }
    return value;
}

void sc_acc_init(sc_acc *a)
{
    if (a == NULL) {
        return;
    }
    a->n = 0;
    a->w = 0.0;
    a->w2 = 0.0;
    a->sum_wx = 0.0;
    a->sum_wxx = 0.0;
    a->mean = 0.0;
    a->m2 = 0.0;
    a->origin = 0.0;
    a->shift_mean = 0.0;
}

int sc_acc_push(sc_acc *a, double x, double w)
{
    if (a == NULL || !isfinite(x) || !isfinite(w) || !(w > 0.0)) {
        return -1;
    }

    double old_w = a->w;
    double new_w = old_w + w;
    if (!isfinite(new_w)) {
        return -1;
    }

    if (a->n == 0) {
        a->origin = x;
        a->shift_mean = 0.0;
    }

    /* Weighted Welford update in coordinates relative to the first value.
     * The translated coordinate stays small for a stream centered at 1e9,
     * so the running mean does not repeatedly round a ~1e9 accumulator. */
    double y = x - a->origin;
    double delta_y = y - a->shift_mean;
    double new_shift_mean = a->shift_mean + delta_y * (w / new_w);
    double added_m2 = w * delta_y * (y - new_shift_mean);
    double new_mean = a->origin + new_shift_mean;
    if (!isfinite(y) || !isfinite(new_shift_mean) || !isfinite(added_m2) ||
        !isfinite(new_mean)) {
        return -1;
    }

    a->n += 1;
    a->w = new_w;
    a->w2 += w * w;
    a->sum_wx += w * x;
    a->sum_wxx += w * x * x;
    a->shift_mean = new_shift_mean;
    a->mean = new_mean;
    a->m2 += added_m2;
    if (a->m2 < 0.0) {
        a->m2 = 0.0;
    }
    return 0;
}

int sc_acc_stream(sc_acc *a, const double *xw, size_t rows)
{
    if (a == NULL || (rows != 0 && xw == NULL)) {
        return -1;
    }
    for (size_t i = 0; i < rows; i++) {
        if (sc_acc_push(a, xw[2 * i], xw[2 * i + 1]) != 0) {
            return -1;
        }
    }
    return 0;
}

int sc_acc_merge(const sc_acc *a, const sc_acc *b, sc_acc *out)
{
    if (a == NULL || b == NULL || out == NULL) {
        return -1;
    }
    if (a->n == 0) {
        *out = *b;
        return 0;
    }
    if (b->n == 0) {
        *out = *a;
        return 0;
    }

    const long long merged_n = a->n + b->n;
    const double wa = a->w;
    const double wb = b->w;
    const double merged_w = wa + wb;
    const double m2_a = a->m2;
    const double m2_b = b->m2;

    if (!(merged_w > 0.0) || !isfinite(merged_w)) {
        sc_acc_init(out);
        return 0;
    }

    /* Merge in the coordinate system of a's fixed origin.  When all shards
     * contain observations near 1e9, combining absolute means directly
     * would round large products; translated means stay O(1..10). */
    const double ref = a->origin;
    const double rel_a = a->shift_mean;
    const double abs_b = sc_acc_mean(b);
    const double rel_b = abs_b - ref;
    if (!isfinite(rel_a) || !isfinite(rel_b)) {
        sc_acc_init(out);
        return -1;
    }

    const double rel_mean = (wa * rel_a + wb * rel_b) / merged_w;
    const double mean_delta = rel_a - rel_b;
    const double between = (wa * wb / merged_w) * mean_delta * mean_delta;
    double merged_m2 = m2_a + m2_b + between;
    if (!isfinite(merged_m2) || merged_m2 < 0.0) {
        merged_m2 = 0.0;
    }
    const double merged_mean = ref + rel_mean;
    if (!isfinite(merged_mean)) {
        sc_acc_init(out);
        return -1;
    }

    out->n = merged_n;
    out->w = merged_w;
    out->w2 = a->w2 + b->w2;
    out->sum_wx = a->sum_wx + b->sum_wx;
    out->sum_wxx = a->sum_wxx + b->sum_wxx;
    out->mean = merged_mean;
    out->m2 = merged_m2;
    out->origin = ref;
    out->shift_mean = rel_mean;
    return 0;
}

double sc_acc_mean(const sc_acc *a)
{
    if (a == NULL || a->n <= 0) {
        return NAN;
    }
    return a->origin + a->shift_mean;
}

double sc_acc_neff(const sc_acc *a)
{
    return (a != NULL && a->w2 > 0.0) ? (a->w * a->w) / a->w2 : 0.0;
}

double sc_acc_variance(const sc_acc *a)
{
    if (a == NULL || a->n < 2 || !(a->w > 0.0)) {
        return NAN;
    }

    /* The weighted centered sum has weight units.  Normalize by total
     * weight and apply the same n/(n-1) Bessel correction as the closed
     * form for unit weights.  This is invariant to multiplying every
     * weight by a positive constant and to shifting all observations. */
    double denominator = a->w * ((double)(a->n - 1) / (double)a->n);
    if (!(denominator > 0.0) || !isfinite(denominator)) {
        return NAN;
    }
    double variance = a->m2 / denominator;
    if (!isfinite(variance) || variance < 0.0) {
        return 0.0;
    }
    return variance;
}

int sc_summarize_stream(const char *path, size_t shards, sc_summary *out)
{
    if (path == NULL || out == NULL || shards == 0) {
        return -1;
    }

    FILE *f = fopen(path, "rb");
    if (f == NULL) {
        return -1;
    }

    unsigned char header[SC_HEADER_BYTES];
    if (fread(header, 1, sizeof(header), f) != sizeof(header) ||
        memcmp(header, SC_MAGIC, 8) != 0) {
        fclose(f);
        return -1;
    }

    uint64_t rows64 = sc_decode_u64(header + 8);
    if (rows64 == 0 || rows64 > (uint64_t)LLONG_MAX ||
        rows64 > (uint64_t)SIZE_MAX) {
        fclose(f);
        return -1;
    }
    long long rows = (long long)rows64;
    size_t slot_count = shards < rows64 ? shards : (size_t)rows64;

    sc_acc *parts = (sc_acc *)calloc(slot_count, sizeof(*parts));
    if (parts == NULL) {
        fclose(f);
        return -2;
    }
    for (size_t i = 0; i < slot_count; i++) {
        sc_acc_init(&parts[i]);
    }

    unsigned char *chunk = (unsigned char *)malloc(SC_IO_CHUNK);
    if (chunk == NULL) {
        free(parts);
        fclose(f);
        return -2;
    }

    size_t pos = 0;
    size_t len = 0;
    int rc = 0;

    for (long long row = 0; row < rows; row++) {
        while (len - pos < 16u) {
            if (pos > 0) {
                memmove(chunk, chunk + pos, len - pos);
                len -= pos;
                pos = 0;
            }
            size_t wanted = SC_IO_CHUNK - len;
            size_t got = fread(chunk + len, 1, wanted, f);
            len += got;
            if (got == 0) {
                rc = -1;
                goto done;
            }
        }

        double x = sc_decode_f64(chunk + pos);
        double w = sc_decode_f64(chunk + pos + 8);
        size_t slot = (size_t)row % shards;
        if (sc_acc_push(&parts[slot], x, w) != 0) {
            rc = -3;
            goto done;
        }
        pos += 16;
    }

    /* Reject truncated/extra files exactly like the CLI contract. */
    if (pos < len || fgetc(f) != EOF || ferror(f)) {
        rc = -1;
        goto done;
    }

    sc_acc total;
    sc_acc_init(&total);
    for (size_t i = 0; i < slot_count; i++) {
        if (parts[i].n == 0) {
            continue;
        }
        sc_acc merged;
        if (sc_acc_merge(&total, &parts[i], &merged) != 0) {
            rc = -2;
            goto done;
        }
        total = merged;
    }

    if (total.n < 2) {
        rc = -4;
        goto done;
    }

    out->count = total.n;
    out->weight_sum = total.w;
    out->weight_sq_sum = total.w2;
    out->mean = sc_acc_mean(&total);
    out->variance = sc_acc_variance(&total);
    out->neff = sc_acc_neff(&total);
    out->shards = shards;

    if (!isfinite(out->mean) || !isfinite(out->variance) ||
        !isfinite(out->neff)) {
        rc = -5;
        goto done;
    }

done:
    free(chunk);
    free(parts);
    fclose(f);
    return rc;
}

static int sc_read_value_rows(const char *path, double *values, size_t capacity,
                              size_t *count_out)
{
    if (path == NULL || values == NULL || count_out == NULL) {
        return -1;
    }
    FILE *f = fopen(path, "rb");
    if (f == NULL) {
        return -1;
    }

    unsigned char header[SC_HEADER_BYTES];
    if (fread(header, 1, sizeof(header), f) != sizeof(header) ||
        memcmp(header, SC_MAGIC, 8) != 0) {
        fclose(f);
        return -1;
    }
    uint64_t rows64 = sc_decode_u64(header + 8);
    if (rows64 == 0 || rows64 > (uint64_t)SIZE_MAX || rows64 > capacity) {
        fclose(f);
        return -1;
    }

    size_t count = 0;
    unsigned char record[16];
    while (count < rows64) {
        if (fread(record, 1, sizeof(record), f) != sizeof(record)) {
            fclose(f);
            return -1;
        }
        double x = sc_decode_f64(record);
        double w = sc_decode_f64(record + 8);
        if (!isfinite(x) || !isfinite(w) || !(w > 0.0)) {
            fclose(f);
            return -1;
        }
        values[count++] = x;
    }
    if (fgetc(f) != EOF || ferror(f)) {
        fclose(f);
        return -1;
    }
    *count_out = count;
    fclose(f);
    return 0;
}

int sc_robust_scale_files(const char *path_a, const char *path_b,
                          double *out_scale)
{
    if (path_a == NULL || path_b == NULL || out_scale == NULL) {
        return -1;
    }

    unsigned char header_a[SC_HEADER_BYTES];
    unsigned char header_b[SC_HEADER_BYTES];
    FILE *fa = fopen(path_a, "rb");
    if (fa == NULL) {
        return -1;
    }
    if (fread(header_a, 1, sizeof(header_a), fa) != sizeof(header_a) ||
        memcmp(header_a, SC_MAGIC, 8) != 0) {
        fclose(fa);
        return -1;
    }
    fclose(fa);

    FILE *fb = fopen(path_b, "rb");
    if (fb == NULL) {
        return -1;
    }
    if (fread(header_b, 1, sizeof(header_b), fb) != sizeof(header_b) ||
        memcmp(header_b, SC_MAGIC, 8) != 0) {
        fclose(fb);
        return -1;
    }
    fclose(fb);

    uint64_t rows_a = sc_decode_u64(header_a + 8);
    uint64_t rows_b = sc_decode_u64(header_b + 8);
    if (rows_a == 0 || rows_b == 0 ||
        rows_a > (uint64_t)SIZE_MAX - rows_b) {
        return -1;
    }
    size_t total = (size_t)rows_a + (size_t)rows_b;
    double *values = (double *)malloc(total * sizeof(double));
    if (values == NULL) {
        return -2;
    }

    size_t count_a = 0;
    size_t count_b = 0;
    int rc = sc_read_value_rows(path_a, values, total, &count_a);
    if (rc == 0) {
        rc = sc_read_value_rows(path_b, values + count_a, total - count_a,
                                &count_b);
    }
    if (rc != 0 || count_a + count_b != total) {
        free(values);
        return rc == 0 ? -1 : rc;
    }

    double scale = sc_robust_scale(values, total);
    free(values);
    if (!isfinite(scale) || scale < 0.0) {
        return -3;
    }
    *out_scale = scale;
    return 0;
}

int sc_log_softmax(const double *z, size_t k, double *out)
{
    if (z == NULL || out == NULL || k == 0) {
        return -1;
    }

    double maximum = z[0];
    for (size_t i = 0; i < k; i++) {
        if (!isfinite(z[i])) {
            return -1;
        }
        if (z[i] > maximum) {
            maximum = z[i];
        }
    }

    /* Shift by the maximum before exponentiation.  The shifted values
     * are non-positive, so exp() cannot overflow; the log-sum-exp form
     * remains finite for scores around +/-1000 and for k > 128. */
    double sum_exp = 0.0;
    for (size_t i = 0; i < k; i++) {
        double shifted = z[i] - maximum;
        /* Values far below the minimum representable probability contribute
         * zero; clamping also keeps libm behavior uniform across platforms. */
        double e = (shifted < -745.0) ? 0.0 : exp(shifted);
        sum_exp += e;
    }
    if (!(sum_exp > 0.0) || !isfinite(sum_exp)) {
        return -2;
    }

    double log_sum_exp = log(sum_exp);
    for (size_t i = 0; i < k; i++) {
        out[i] = z[i] - maximum - log_sum_exp;
        if (!isfinite(out[i])) {
            return -3;
        }
    }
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
    /* Avoid rounding lo + hi when both are near 1e9. */
    return lo + 0.5 * (hi - lo);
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
