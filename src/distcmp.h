#ifndef DISTCMP_H
#define DISTCMP_H

#include <stddef.h>
#include <stdint.h>

typedef struct {
    uint64_t n;
    uint64_t positive;
    uint64_t unique_points;
    double weight_0;
    double weight_1;
    double ks_stat;
    double ks_at;
    double ks_signed;
    double w1_distance;
    double w1_normalized;
} DistCmpResult;

enum DistCmpStatus {
    DISTCMP_OK = 0,
    DISTCMP_INVALID = 1,
    DISTCMP_IO = 2,
    DISTCMP_OVERFLOW = 3
};

int distcmp_flat(const double *flat, size_t n, size_t shard_rows, DistCmpResult *out);
int distcmp_file(const char *path, size_t shard_rows, DistCmpResult *out);

#endif
