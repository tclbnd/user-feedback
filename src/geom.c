#include "geom.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint64_t read_u64(const unsigned char *p)
{
    uint64_t value = 0;
    for (unsigned i = 0; i < 8; ++i)
        value |= (uint64_t)p[i] << (8 * i);
    return value;
}

static double read_double(const unsigned char *p)
{
    const uint64_t bits = read_u64(p);
    double value;
    memcpy(&value, &bits, sizeof value);
    return value;
}

static int summarize(const double *flat, const unsigned char *records, uint64_t layout,
                     size_t n, size_t shard_rows, GeomResult *out)
{
    if (!n || !shard_rows || !out)
        return ACC_INVALID;

    double weight = 0.0, linear = 0.0, product = 1.0, reciprocal = 0.0;
    double logs = 0.0, logs_sq = 0.0;
    uint64_t positive = 0;
    for (size_t i = 0; i < n; ++i) {
        const unsigned char *p = records ? records + 16 * i : NULL;
        const double x = flat ? flat[2 * i] : read_double(p);
        const double w = flat ? flat[2 * i + 1]
                              : (layout ? (double)read_u64(p + 8) : read_double(p + 8));
        if (!isfinite(w) || w < 0.0)
            return ACC_INVALID;
        if (w == 0.0)
            continue;
        if (!isfinite(x) || x <= 0.0)
            return ACC_INVALID;
        const double lx = log(x);
        ++positive;
        weight += w;
        linear += w * x;
        product *= pow(x, w);
        reciprocal += w * (1.0 / x);
        logs += w * lx;
        logs_sq += w * lx * lx;
    }
    if (!positive)
        return ACC_INVALID;

    const double mean_log = logs / weight;
    const double variance = fmax(0.0, logs_sq / weight - mean_log * mean_log);
    *out = (GeomResult){n, positive, linear / weight, pow(product, 1.0 / weight),
                        weight / reciprocal, sqrt(variance), sqrt(exp(variance) - 1.0)};
    if (!isfinite(out->arith_mean) || !isfinite(out->geom_mean) ||
        !isfinite(out->harm_mean) || !isfinite(out->gcv))
        return ACC_RANGE;
    return ACC_OK;
}

int acc_flat(const double *flat, size_t n, size_t shard_rows, GeomResult *out)
{
    if (!flat || n > SIZE_MAX / (2 * sizeof *flat))
        return ACC_INVALID;
    return summarize(flat, NULL, 0, n, shard_rows, out);
}

int acc_file(const char *path, size_t shard_rows, GeomResult *out)
{
    if (!path || !shard_rows || !out)
        return ACC_INVALID;
    FILE *f = fopen(path, "rb");
    if (!f)
        return ACC_IO;
    if (fseek(f, 0, SEEK_END) != 0) {
        fclose(f);
        return ACC_IO;
    }
    const long size = ftell(f);
    if (size < 0 || fseek(f, 0, SEEK_SET) != 0) {
        fclose(f);
        return ACC_IO;
    }
    if (size < 24) {
        fclose(f);
        return ACC_INVALID;
    }
    unsigned char *data = malloc((size_t)size);
    if (!data) {
        fclose(f);
        return ACC_IO;
    }
    const size_t read = fread(data, 1, (size_t)size, f);
    fclose(f);

    int status = ACC_INVALID;
    if (read != (size_t)size) {
        status = ACC_IO;
    } else if (memcmp(data, "GEOM01\0\0", 8) == 0) {
        const uint64_t n = read_u64(data + 8);
        const uint64_t layout = read_u64(data + 16);
        if (layout <= 1 && n <= ((size_t)size - 24) / 16)
            status = summarize(NULL, data + 24, layout, (size_t)n, shard_rows, out);
    }
    free(data);
    return status;
}
