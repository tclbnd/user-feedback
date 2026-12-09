#define _POSIX_C_SOURCE 200809L

#include "geom.h"

#include <math.h>
#include <stdint.h>
#include <string.h>
#include <limits.h>

#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#define GEOM_MAGIC "GEOM01\0\0"
#define LAYOUT_FLOAT 0u
#define LAYOUT_COUNT 1u
#define MAX_EXACT_COUNT (UINT64_C(1) << 53)

static uint64_t load_le64(const unsigned char *p)
{
    uint64_t value;
    memcpy(&value, p, sizeof(value));

#if defined(__BYTE_ORDER__) && defined(__ORDER_BIG_ENDIAN__) && \
    __BYTE_ORDER__ == __ORDER_BIG_ENDIAN__
    value = __builtin_bswap64(value);
#endif
    return value;
}

static double load_le_double(const unsigned char *p)
{
    const uint64_t bits = load_le64(p);
    double value;
    memcpy(&value, &bits, sizeof(value));
    return value;
}

typedef struct {
    double x;
    double weight;
} Row;

typedef struct {
    double sum;
    double correction;
} KahanSum;

static inline void kahan_add(KahanSum *accumulator, double value)
{
    const double adjusted = value - accumulator->correction;
    const double new_sum = accumulator->sum + adjusted;
    accumulator->correction = (new_sum - accumulator->sum) - adjusted;
    accumulator->sum = new_sum;
}

static int read_row(const double *flat, const unsigned char *records, uint64_t layout,
                    size_t i, Row *row)
{
    const unsigned char *record = records ? records + 16 * i : NULL;

    if (flat != NULL) {
        row->x = flat[2 * i];
        row->weight = flat[2 * i + 1];
        return ACC_OK;
    }

    row->x = load_le_double(record);
    if (layout == LAYOUT_FLOAT) {
        row->weight = load_le_double(record + 8);
    } else {
        const uint64_t count = load_le64(record + 8);
        if (count > MAX_EXACT_COUNT)
            return ACC_INVALID;
        row->weight = (double)count;
    }
    return ACC_OK;
}

static int accumulate(const double *flat, const unsigned char *records, uint64_t layout,
                      size_t n, size_t shard_rows, GeomResult *out)
{
    if (n == 0 || shard_rows == 0 || out == NULL)
        return ACC_INVALID;
    if (flat == NULL && records == NULL)
        return ACC_INVALID;

    /*
     * First pass validates every record and finds scales that keep all later
     * products in binary64 range.  Weights are normalized by their maximum and
     * readings by their maximum; reciprocal terms are scaled with frexp so a
     * weight/read pairing spanning the full finite double range cannot overflow.
     */
    double weight_max = 0.0;
    double x_max = 0.0;
    double reference_x = 0.0;
    int reciprocal_exponent_max = INT_MIN;
    uint64_t positive = 0;

    for (size_t i = 0; i < n; ++i) {
        Row row;
        const int status = read_row(flat, records, layout, i, &row);
        if (status != ACC_OK)
            return status;

        /* Zero-weight rows still contain readings that must be valid. */
        if (!isfinite(row.weight) || row.weight < 0.0 ||
            !isfinite(row.x) || row.x <= 0.0)
            return ACC_INVALID;
        if (row.weight == 0.0)
            continue;

        int weight_exponent;
        int x_exponent;
        (void)frexp(row.weight, &weight_exponent);
        (void)frexp(row.x, &x_exponent);
        const int reciprocal_exponent = weight_exponent - x_exponent;

        if (positive == 0) {
            weight_max = row.weight;
            x_max = row.x;
            reference_x = row.x;
            reciprocal_exponent_max = reciprocal_exponent;
        } else {
            if (row.weight > weight_max) {
                weight_max = row.weight;
                reference_x = row.x;
            }
            if (row.x > x_max)
                x_max = row.x;
            if (reciprocal_exponent > reciprocal_exponent_max)
                reciprocal_exponent_max = reciprocal_exponent;
        }
        ++positive;
    }

    if (positive == 0)
        return ACC_INVALID;

    /*
     * Center logs around a reading carrying a maximum weight.  Unit scaling
     * adds one large common offset to every log; subtracting this reference
     * keeps the moment calculations in a small-magnitude domain and makes
     * scale changes preserve log_sd/gcv to binary64 precision.  The mean is
     * accumulated first; a final centered pass computes the population
     * variance without subtracting two large moments.
     */
    const double reference_log = log(reference_x);

    KahanSum normalized_weight = {0.0, 0.0};
    KahanSum scaled_linear = {0.0, 0.0};
    KahanSum scaled_reciprocal = {0.0, 0.0};
    KahanSum weighted_logs = {0.0, 0.0};

    for (size_t i = 0; i < n; ++i) {
        Row row;
        if (read_row(flat, records, layout, i, &row) != ACC_OK)
            return ACC_INVALID;
        if (row.weight == 0.0)
            continue;

        const double q = row.weight / weight_max;
        const double scaled_x = row.x / x_max;
        const double shifted_log = log(row.x) - reference_log;

        kahan_add(&normalized_weight, q);
        kahan_add(&scaled_linear, q * scaled_x);
        kahan_add(&weighted_logs, q * shifted_log);

        int weight_exponent;
        int x_exponent;
        const double weight_mantissa = frexp(row.weight, &weight_exponent);
        const double x_mantissa = frexp(row.x, &x_exponent);
        const int reciprocal_shift =
            (weight_exponent - x_exponent) - reciprocal_exponent_max;
        const double scaled_reciprocal_value =
            (weight_mantissa / x_mantissa) * ldexp(1.0, reciprocal_shift);
        kahan_add(&scaled_reciprocal, scaled_reciprocal_value);
    }

    const double weight_sum = normalized_weight.sum;
    const double mean_shifted_log = weighted_logs.sum / weight_sum;

    KahanSum squared_deviations = {0.0, 0.0};
    for (size_t i = 0; i < n; ++i) {
        Row row;
        if (read_row(flat, records, layout, i, &row) != ACC_OK)
            return ACC_INVALID;
        if (row.weight == 0.0)
            continue;

        const double q = row.weight / weight_max;
        const double shifted_log = log(row.x) - reference_log;
        const double deviation = shifted_log - mean_shifted_log;
        kahan_add(&squared_deviations, q * deviation * deviation);
    }

    double variance = squared_deviations.sum / weight_sum;
    if (variance < 0.0)
        variance = 0.0;

    double arith_ratio = scaled_linear.sum / weight_sum;
    if (arith_ratio > 1.0)
        arith_ratio = 1.0;
    const double arith_mean = x_max * arith_ratio;
    const double geom_mean = reference_x * exp(mean_shifted_log);
    const double log_sd = sqrt(variance);
    const double gcv = sqrt(expm1(variance));

    int weight_max_exponent;
    const double weight_max_mantissa = frexp(weight_max, &weight_max_exponent);
    const double harmonic_scale =
        ldexp(weight_max_mantissa,
              weight_max_exponent - reciprocal_exponent_max);
    const double harm_mean =
        harmonic_scale * (weight_sum / scaled_reciprocal.sum);

    if (!isfinite(arith_mean) || !isfinite(geom_mean) || !isfinite(harm_mean) ||
        !isfinite(log_sd) || !isfinite(gcv))
        return ACC_RANGE;

    *out = (GeomResult){n, positive, arith_mean, geom_mean, harm_mean, log_sd, gcv};
    return ACC_OK;
}

int acc_flat(const double *flat, size_t n, size_t shard_rows, GeomResult *out)
{
    if (out == NULL || shard_rows == 0)
        return ACC_INVALID;
    if (flat == NULL || n == 0)
        return ACC_INVALID;
    if (n > SIZE_MAX / (2 * sizeof(*flat)))
        return ACC_INVALID;
    return accumulate(flat, NULL, 0, n, shard_rows, out);
}

int acc_file(const char *path, size_t shard_rows, GeomResult *out)
{
    if (path == NULL || shard_rows == 0 || out == NULL)
        return ACC_INVALID;

    const int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return ACC_IO;

    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) ||
        (uint64_t)st.st_size > SIZE_MAX) {
        close(fd);
        return ACC_IO;
    }
    if (st.st_size < 24) {
        close(fd);
        return ACC_INVALID;
    }

    const size_t map_size = (size_t)st.st_size;
    void *mapping = mmap(NULL, map_size, PROT_READ, MAP_PRIVATE, fd, 0);
    close(fd);

    if (mapping == MAP_FAILED)
        return ACC_IO;

    const unsigned char *data = (const unsigned char *)mapping;
    int status = ACC_INVALID;

    if (memcmp(data, GEOM_MAGIC, sizeof(GEOM_MAGIC) - 1) == 0) {
        const uint64_t n = load_le64(data + 8);
        const uint64_t layout = load_le64(data + 16);
        const uint64_t file_size = (uint64_t)map_size;
        uint64_t expected_size = 0;
        int length_valid = 0;

        if (n <= (UINT64_MAX - UINT64_C(24)) / UINT64_C(16)) {
            expected_size = UINT64_C(24) + n * UINT64_C(16);
            length_valid = (file_size == expected_size);
        }

        if (layout <= LAYOUT_COUNT && length_valid && n <= SIZE_MAX) {
            status = accumulate(NULL, data + 24, layout, (size_t)n,
                                shard_rows, out);
        }
    }

    munmap(mapping, map_size);
    return status;
}
