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

/* Kahan compensated accumulation: keeps addition order irrelevant up to
 * double rounding even for the wide weight and baseline ranges in the spec. */
static void kahan(double *sum, double *comp, double value) {
    double adjusted = value - *comp;
    double next = *sum + adjusted;
    *comp = (next - *sum) - adjusted;
    *sum = next;
}

/* Midpoint quantile on merged equal-value tiers.  cum[j] is the cumulative
 * weight proportion through tier j (cum[k-1] == 1); tier j owns probability
 * point (cum[j-1] + cum[j]) / 2, with linear interpolation between tiers and
 * extension to the min/max beyond the end points. */
static double quantile(const Row *tiers, const double *cum, size_t k, double p) {
    double first_mid = cum[0] / 2.0;
    if (p <= first_mid) return tiers[0].x;
    for (size_t j = 1; j < k; ++j) {
        double midpoint = (cum[j - 1] + cum[j]) / 2.0;
        if (p <= midpoint) {
            double previous = j == 1 ? first_mid : (cum[j - 2] + cum[j - 1]) / 2.0;
            double fraction = (p - previous) / (midpoint - previous);
            return tiers[j - 1].x + fraction * (tiers[j].x - tiers[j - 1].x);
        }
    }
    return tiers[k - 1].x;
}

/* Integral of the step quantile G(u) over [lo, hi], where G(u) equals the
 * tier value on (cum[j-1], cum[j]].  A trimming edge falling inside a tier
 * only includes the overlapping probability mass; whole tiers are never split
 * by tie ordering, only by the deterministic overlap interval. */
static double step_integral(const Row *tiers, const double *cum,
                            size_t k, double lo, double hi) {
    if (!(hi > lo)) return 0.0;
    double total = 0.0, comp = 0.0, lower = lo;
    for (size_t j = 0; j < k && lower < hi; ++j) {
        double start = j == 0 ? 0.0 : cum[j - 1];
        double end = cum[j];
        if (end <= lower) continue;
        double upper = end < hi ? end : hi;
        if (upper > lower && lower < end && upper > start) {
            double from = lower > start ? lower : start;
            kahan(&total, &comp, tiers[j].x * (upper - from));
        }
        lower = end;
    }
    return total;
}

int tail_audit_buffer(const double *flat, size_t n, double alpha, size_t shard, tail_result_t *out) {
    (void)shard; /* batch size changes only scheduling, never the result */
    if (!flat || !out || !shard || !(alpha > 0 && alpha < 0.5) ||
        !n || n > SIZE_MAX / sizeof(Row)) return -1;
    Row *rows = malloc(n * sizeof(*rows));
    double *cum = malloc(n * sizeof(*cum));
    if (!rows || !cum) {
        free(rows);
        free(cum);
        return -2;
    }
    *out = (tail_result_t){.n = n};
    size_t positive = 0;
    int status = -1;
    for (size_t i = 0; i < n; ++i) {
        double x = flat[2 * i], w = flat[2 * i + 1];
        if (!isfinite(x) || !isfinite(w) || w < 0.0) goto done;
        if (w == 0.0) continue; /* zero-weight rows count in n but never bias stats */
        rows[positive++] = (Row){x, w};
    }
    if (!positive) goto done;

    qsort(rows, positive, sizeof(*rows), compare);

    /* Merge adjacent equal values into one weighted tier so duplicate values
     * are handled atomically regardless of arrival order. */
    size_t k = 1;
    for (size_t i = 1; i < positive; ++i) {
        if (rows[i].x == rows[k - 1].x) {
            rows[k - 1].w += rows[i].w;
        } else {
            rows[k++] = rows[i];
        }
    }
    for (size_t j = 0; j < k; ++j) {
        if (!isfinite(rows[j].w)) goto done;
    }

    /* Total positive weight with compensated summation.  Overflowing weight
     * units are rescaled once by their largest tier; this leaves every ratio
     * unchanged but keeps cumulative proportions representable. */
    double total = 0.0, total_comp = 0.0, max_w = 0.0;
    for (size_t j = 0; j < k; ++j) {
        kahan(&total, &total_comp, rows[j].w);
        if (rows[j].w > max_w) max_w = rows[j].w;
    }
    if (!isfinite(total)) {
        double scale = max_w > 0.0 ? max_w : 1.0;
        total = 0.0; total_comp = 0.0;
        for (size_t j = 0; j < k; ++j) {
            rows[j].w /= scale;
            kahan(&total, &total_comp, rows[j].w);
        }
    }
    if (!(total > 0.0) || !isfinite(total)) goto done;

    double running = 0.0, run_comp = 0.0;
    for (size_t j = 0; j < k; ++j) {
        kahan(&running, &run_comp, rows[j].w);
        cum[j] = running / total;
    }
    cum[k - 1] = 1.0;

    out->positive = positive;
    out->q_low = quantile(rows, cum, k, alpha);
    out->median = quantile(rows, cum, k, 0.5);
    out->q_high = quantile(rows, cum, k, 1.0 - alpha);

    double lower_integral = step_integral(rows, cum, k, 0.0, alpha);
    double upper_integral = step_integral(rows, cum, k, 1.0 - alpha, 1.0);
    double middle_integral = step_integral(rows, cum, k, alpha, 1.0 - alpha);
    out->lower_cvar = lower_integral / alpha;
    out->upper_cvar = upper_integral / alpha;
    out->trimmed_mean = middle_integral / (1.0 - 2.0 * alpha);

    /* Winsorized population moments.  Work in scale-free internal units: pick a
     * representative winsorized spread s and divide every relative deviation by
     * s.  Raw moments of z/s stay O(1) even when value units approach the double
     * range, so z^3/z^4 cannot overflow; location keeps its original units and
     * only the dispersion is multiplied back by s.  Anchoring at a data value
     * also stops a huge common baseline from cancelling a narrow variation. */
    double mean_z = 0.0, mean_z_comp = 0.0;
    double anchor = fmax(out->q_low, fmin(rows[0].x, out->q_high));
    double spread = out->q_high - out->q_low;
    if (!(spread > 0.0) || !isfinite(spread)) {
        spread = fabs(anchor) > 0.0 ? fabs(anchor) : 1.0;
    }
    for (size_t j = 0; j < k; ++j) {
        double y = fmax(out->q_low, fmin(rows[j].x, out->q_high));
        kahan(&mean_z, &mean_z_comp, (rows[j].w / total) * ((y - anchor) / spread));
    }
    if (!isfinite(mean_z)) goto done;

    double a2 = 0.0, a2_comp = 0.0;
    double a3 = 0.0, a3_comp = 0.0;
    double a4 = 0.0, a4_comp = 0.0;
    for (size_t j = 0; j < k; ++j) {
        double y = fmax(out->q_low, fmin(rows[j].x, out->q_high));
        double z = (y - anchor) / spread;
        double weight = rows[j].w / total;
        double z2 = z * z;
        kahan(&a2, &a2_comp, weight * z2);
        kahan(&a3, &a3_comp, weight * z2 * z);
        kahan(&a4, &a4_comp, weight * z2 * z2);
    }
    double m2 = a2 - mean_z * mean_z;
    double m3 = a3 - 3.0 * mean_z * a2 + 2.0 * mean_z * mean_z * mean_z;
    double m4 = a4 - 4.0 * mean_z * a3 + 6.0 * mean_z * mean_z * a2
                - 3.0 * mean_z * mean_z * mean_z * mean_z;
    if (!isfinite(m2) || m2 < 0.0) m2 = 0.0;
    double std_internal = sqrt(m2);
    out->winsor_std = std_internal * spread;

    out->has_shape = 0;
    out->winsor_skew = 0.0;
    out->winsor_excess = 0.0;
    if (m2 > 0.0 && isfinite(m3) && isfinite(m4) && isfinite(std_internal)) {
        double skew = m3 / (m2 * std_internal);
        double excess = m4 / (m2 * m2) - 3.0;
        if (isfinite(skew) && isfinite(excess)) {
            out->winsor_skew = skew;
            out->winsor_excess = excess;
            out->has_shape = 1;
        }
    }
    status = 0;
done:
    free(rows);
    free(cum);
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
