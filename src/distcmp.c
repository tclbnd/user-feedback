#define _POSIX_C_SOURCE 200809L

#include "distcmp.h"

#include <fcntl.h>
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

/* One positive input record.  The file/flat validators reject every other
 * record before an entry is placed here. */
typedef struct {
    double x;
    double w;
    int group;
} Row;

/* One strictly merged support coordinate.  a/b are group masses rescaled by
 * that group's own binary exponent, so groups with totals hundreds of orders
 * apart never share a multiplicative denominator. */
typedef struct {
    double x;
    double a;
    double b;
} Point;

/* Neumaier compensated nonnegative summation. */
typedef struct {
    double sum;
    double comp;
} CompSum;

static void comp_add(CompSum *z, double x)
{
    double t = z->sum + x;
    if (fabs(z->sum) >= fabs(x))
        z->comp += (z->sum - t) + x;
    else
        z->comp += (x - t) + z->sum;
    z->sum = t;
}

static double comp_value(const CompSum *z)
{
    return z->sum + z->comp;
}

static uint64_t load_le_u64(const unsigned char *p)
{
    uint64_t v = 0;
    for (int i = 0; i < 8; ++i)
        v |= (uint64_t)p[i] << (8 * i);
    return v;
}

static double load_le_f64(const unsigned char *p)
{
    uint64_t bits = load_le_u64(p);
    double d;
    memcpy(&d, &bits, sizeof(d));
    return d;
}

static int cmp_row_x(const void *pa, const void *pb)
{
    const Row *a = (const Row *)pa;
    const Row *b = (const Row *)pb;
    if (a->x < b->x)
        return -1;
    if (a->x > b->x)
        return 1;
    return 0;
}

static double clamp_unit(double x)
{
    if (x > 1.0)
        return 1.0;
    if (x < -1.0)
        return -1.0;
    return x;
}

/* Sort, merge identical coordinates, evaluate both CDF directions and all
 * reported metrics.  Ownership of rows is transferred and freed here. */
static int analyze_rows(Row *rows, size_t m, uint64_t total_n,
                        DistCmpResult *out)
{
    if (rows == NULL || out == NULL || m == 0)
        return DISTCMP_INVALID;

    double max_w0 = 0.0, max_w1 = 0.0;
    int has0 = 0, has1 = 0;
    for (size_t i = 0; i < m; ++i) {
        if (rows[i].group == 0) {
            has0 = 1;
            if (rows[i].w > max_w0)
                max_w0 = rows[i].w;
        } else {
            has1 = 1;
            if (rows[i].w > max_w1)
                max_w1 = rows[i].w;
        }
    }
    if (!has0 || !has1 || !(max_w0 > 0.0) || !(max_w1 > 0.0))
        return DISTCMP_INVALID;

    const int exp0 = ilogb(max_w0);
    const int exp1 = ilogb(max_w1);

    qsort(rows, m, sizeof(Row), cmp_row_x);

    Point *points = (Point *)malloc(m * sizeof(*points));
    if (points == NULL) {
        free(rows);
        return DISTCMP_IO;
    }

    size_t k = 0;
    for (size_t i = 0; i < m;) {
        const double x = rows[i].x; /* validators canonicalize -0.0 */
        size_t j = i;
        CompSum mass0 = {0.0, 0.0};
        CompSum mass1 = {0.0, 0.0};

        while (j < m && rows[j].x == x) {
            const int exponent = (rows[j].group == 0) ? -exp0 : -exp1;
            const double scaled_w = scalbn(rows[j].w, exponent);
            if (rows[j].group == 0)
                comp_add(&mass0, scaled_w);
            else
                comp_add(&mass1, scaled_w);
            ++j;
        }

        points[k].x = x;
        points[k].a = comp_value(&mass0);
        points[k].b = comp_value(&mass1);
        ++k;
        i = j;
    }
    free(rows);

    CompSum total0 = {0.0, 0.0};
    CompSum total1 = {0.0, 0.0};
    for (size_t i = 0; i < k; ++i) {
        comp_add(&total0, points[i].a);
        comp_add(&total1, points[i].b);
    }
    const double scaled_w0 = comp_value(&total0);
    const double scaled_w1 = comp_value(&total1);

    /* Convert the independently rescaled group totals back to binary64.
     * A scaling conversion which becomes infinite is a genuine total-weight
     * overflow, not an intermediate coordinate subtraction overflow. */
    const double weight0 = scalbn(scaled_w0, exp0);
    const double weight1 = scalbn(scaled_w1, exp1);
    if (!isfinite(weight0) || !isfinite(weight1)) {
        free(points);
        return DISTCMP_OVERFLOW;
    }
    if (!(scaled_w0 > 0.0) || !(scaled_w1 > 0.0)) {
        free(points);
        return DISTCMP_INVALID;
    }

    double *d = (double *)malloc(k * sizeof(*d));
    unsigned char *tail_recover = (unsigned char *)malloc(k * sizeof(*tail_recover));
    if (d == NULL || tail_recover == NULL) {
        free(tail_recover);
        free(d);
        free(points);
        return DISTCMP_IO;
    }

    /* Forward right-continuous CDF difference.  tail_recover marks boundaries
     * where both rounded prefix CDFs have saturated at 1; in that state a tiny
     * but coordinate-amplified right-tail difference is invisible to dp and the
     * reverse survival estimate is the correctly resolved one. */
    CompSum prefix0 = {0.0, 0.0};
    CompSum prefix1 = {0.0, 0.0};
    for (size_t i = 0; i < k; ++i) {
        comp_add(&prefix0, points[i].a);
        comp_add(&prefix1, points[i].b);
        const double c0 = comp_value(&prefix0) / scaled_w0;
        const double c1 = comp_value(&prefix1) / scaled_w1;
        double value = c0 - c1;
        if (!isfinite(value)) {
            free(tail_recover);
            free(d);
            free(points);
            return DISTCMP_INVALID;
        }
        d[i] = clamp_unit(value);
        tail_recover[i] = (c0 == 1.0 && c1 == 1.0) ? 1U : 0U;
    }

    /* Reverse survival scan.  At i this accumulates exactly the masses at
     * coordinates j > i, giving D_i = S1_i - S0_i and protecting late
     * coordinates from prefix-total cancellation.  It is used as the primary
     * value only at the saturated right-tail boundaries identified above. */
    CompSum suffix0 = {0.0, 0.0};
    CompSum suffix1 = {0.0, 0.0};
    for (size_t ii = k; ii > 0; --ii) {
        const size_t i = ii - 1;
        const double s0 = comp_value(&suffix0) / scaled_w0;
        const double s1 = comp_value(&suffix1) / scaled_w1;
        double value = s1 - s0;
        if (!isfinite(value)) {
            free(tail_recover);
            free(d);
            free(points);
            return DISTCMP_INVALID;
        }
        value = clamp_unit(value);
        if (tail_recover[i])
            d[i] = value;

        comp_add(&suffix0, points[i].a);
        comp_add(&suffix1, points[i].b);
    }

    /* Global coordinate recalibration.  E = ilogb(max(|x_first|,|x_last|))
     * makes every scaled coordinate O(1), so opposite-sign spans near the
     * binary64 limits no longer turn a needed interval difference into Inf. */
    int coord_exp = 0;
    double y_prev = 0.0;
    if (k >= 2) {
        const double x_abs_max =
            fmax(fabs(points[0].x), fabs(points[k - 1].x));
        coord_exp = ilogb(x_abs_max);
        y_prev = scalbn(points[0].x, -coord_exp);
    }

    double best_abs = -1.0;
    double best_signed = 0.0;
    double best_at = points[0].x;
    CompSum w1_scaled = {0.0, 0.0};
    CompSum span_scaled = {0.0, 0.0};

    /* Ascending scan plus strict > implements the smallest-coordinate tie
     * rule deterministically.  Equal maxima never replace the first point. */
    for (size_t i = 0; i < k; ++i) {
        const double abs_d = fabs(d[i]);
        if (abs_d > best_abs) {
            best_abs = abs_d;
            best_signed = d[i];
            best_at = points[i].x;
        }

        if (k >= 2 && i + 1 < k) {
            const double y_next = scalbn(points[i + 1].x, -coord_exp);
            double dx = y_next - y_prev;
            if (!(dx > 0.0))
                dx = 0.0;
            comp_add(&span_scaled, dx);
            comp_add(&w1_scaled, abs_d * dx);
            y_prev = y_next;
        }
    }

    double w1_distance = 0.0;
    double w1_normalized = 0.0;
    if (k >= 2) {
        const double w_scaled = comp_value(&w1_scaled);
        const double span = comp_value(&span_scaled);

        /* Restore physical units with one power-of-two scaling.  If this
         * exceeds finite binary64, the true distance is the requested
         * OverflowError rather than an Inf/NaN result. */
        w1_distance = scalbn(w_scaled, coord_exp);
        if (!isfinite(w1_distance)) {
            free(tail_recover);
            free(d);
            free(points);
            return DISTCMP_OVERFLOW;
        }
        if (!(span > 0.0)) {
            free(tail_recover);
            free(d);
            free(points);
            return DISTCMP_INVALID;
        }

        w1_normalized = w_scaled / span;
        if (!isfinite(w1_normalized)) {
            free(tail_recover);
            free(d);
            free(points);
            return DISTCMP_OVERFLOW;
        }
        if (w1_normalized < 0.0)
            w1_normalized = 0.0;
        else if (w1_normalized > 1.0)
            w1_normalized = 1.0;
    }

    if (best_abs < 0.0)
        best_abs = 0.0;
    if (best_abs > 1.0)
        best_abs = 1.0;
    if (!isfinite(best_signed))
        best_signed = 0.0;

    out->n = (uint64_t)total_n;
    out->positive = (uint64_t)m;
    out->unique_points = (uint64_t)k;
    out->weight_0 = weight0;
    out->weight_1 = weight1;
    out->ks_stat = best_abs;
    out->ks_at = best_at;
    out->ks_signed = best_signed;
    out->w1_distance = w1_distance;
    out->w1_normalized = w1_normalized;

    free(tail_recover);
    free(d);
    free(points);
    return DISTCMP_OK;
}

int distcmp_flat(const double *flat, size_t n, size_t shard_rows,
                 DistCmpResult *out)
{
    if (flat == NULL || out == NULL || n == 0 || shard_rows == 0)
        return DISTCMP_INVALID;

    Row *rows = (Row *)malloc(n * sizeof(*rows));
    if (rows == NULL)
        return DISTCMP_IO;

    size_t m = 0;
    size_t pos = 0;
    while (pos < n) {
        size_t remaining = n - pos;
        size_t count = (shard_rows < remaining) ? shard_rows : remaining;
        for (size_t z = 0; z < count; ++z) {
            const size_t i = pos + z;
            const double value = flat[3 * i];
            const double weight = flat[3 * i + 1];
            const double group = flat[3 * i + 2];

            if (!isfinite(value) || !isfinite(weight) || !(weight >= 0.0) ||
                !(group == 0.0 || group == 1.0)) {
                free(rows);
                return DISTCMP_INVALID;
            }

            double canonical_x = value;
            if (canonical_x == 0.0)
                canonical_x = 0.0; /* collapse -0.0 to +0.0 */

            if (weight > 0.0) {
                rows[m].x = canonical_x;
                rows[m].w = weight;
                rows[m].group = (group == 1.0) ? 1 : 0;
                ++m;
            }
        }
        pos += count;
    }

    if (m == 0) {
        free(rows);
        return DISTCMP_INVALID;
    }

    return analyze_rows(rows, m, (uint64_t)n, out);
}

int distcmp_file(const char *path, size_t shard_rows, DistCmpResult *out)
{
    static const unsigned char magic[8] = {'D', 'C', 'M', 'P', '0', '1', 0, 0};

    if (path == NULL || out == NULL || shard_rows == 0)
        return DISTCMP_INVALID;

    int fd = open(path, O_RDONLY);
    if (fd < 0)
        return DISTCMP_IO;

    struct stat st;
    if (fstat(fd, &st) != 0 || st.st_size < 0) {
        close(fd);
        return DISTCMP_IO;
    }

    const uint64_t file_size = (uint64_t)st.st_size;
    if (file_size < 24 || file_size > (uint64_t)SIZE_MAX) {
        close(fd);
        return DISTCMP_INVALID;
    }

    void *mapping = mmap(NULL, (size_t)file_size, PROT_READ, MAP_PRIVATE, fd, 0);
    if (mapping == MAP_FAILED) {
        close(fd);
        return DISTCMP_IO;
    }
    close(fd);

    const unsigned char *base = (const unsigned char *)mapping;
    int rc = DISTCMP_OK;
    Row *rows = NULL;
    size_t m = 0;

    if (memcmp(base, magic, sizeof(magic)) != 0) {
        rc = DISTCMP_INVALID;
        goto cleanup_mapping;
    }

    const uint64_t n = load_le_u64(base + 8);
    const uint64_t layout = load_le_u64(base + 16);
    if (n == 0 || layout > 1 || n > (UINT64_MAX - 24U) / 24U) {
        rc = DISTCMP_INVALID;
        goto cleanup_mapping;
    }

    const uint64_t expected_size = 24U + 24U * n;
    if (file_size != expected_size) {
        rc = DISTCMP_INVALID; /* catches truncation and extra tail bytes */
        goto cleanup_mapping;
    }
    if (n > (uint64_t)(SIZE_MAX / sizeof(Row))) {
        rc = DISTCMP_IO;
        goto cleanup_mapping;
    }

    rows = (Row *)malloc((size_t)n * sizeof(*rows));
    if (rows == NULL) {
        rc = DISTCMP_IO;
        goto cleanup_mapping;
    }

    uint64_t record_index = 0;
    while (record_index < n) {
        const size_t remaining = (size_t)(n - record_index);
        const size_t count =
            (shard_rows < remaining) ? shard_rows : remaining;

        for (size_t z = 0; z < count; ++z) {
            const uint64_t idx = record_index + z;
            const size_t offset = 24U + (size_t)idx * 24U;
            const unsigned char *rec = base + offset;

            double value = load_le_f64(rec);
            double weight = load_le_f64(rec + 8);
            int group;

            if (layout == 0) {
                const double group_value = load_le_f64(rec + 16);
                if (!(group_value == 0.0 || group_value == 1.0)) {
                    rc = DISTCMP_INVALID;
                    goto cleanup_rows;
                }
                group = (group_value == 1.0) ? 1 : 0;
            } else {
                const uint64_t group_value = load_le_u64(rec + 16);
                if (group_value > 1) {
                    rc = DISTCMP_INVALID;
                    goto cleanup_rows;
                }
                group = (int)group_value;
            }

            if (!isfinite(value) || !isfinite(weight) || !(weight >= 0.0)) {
                rc = DISTCMP_INVALID;
                goto cleanup_rows;
            }

            if (value == 0.0)
                value = 0.0;

            if (weight > 0.0) {
                rows[m].x = value;
                rows[m].w = weight;
                rows[m].group = group;
                ++m;
            }
        }
        record_index += count;
    }

    if (m == 0) {
        rc = DISTCMP_INVALID;
        goto cleanup_rows;
    }

    /* Parsing/validation is complete.  Release the zero-copy mapping before
     * the O(n log n) sort/merge so the calculation footprint is not charged
     * with the mapped file pages. */
    if (munmap(mapping, (size_t)file_size) != 0) {
        rc = DISTCMP_IO;
        goto cleanup_rows;
    }
    mapping = NULL;

    /* analyze_rows frees rows on every return path. */
    return analyze_rows(rows, m, n, out);

cleanup_rows:
    free(rows);
cleanup_mapping:
    if (mapping != NULL)
        munmap(mapping, (size_t)file_size);
    return rc;
}
