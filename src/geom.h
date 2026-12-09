#ifndef GEOM_H
#define GEOM_H

#include <stddef.h>
#include <stdint.h>

typedef struct {
    uint64_t n;
    uint64_t positive;
    double arith_mean;
    double geom_mean;
    double harm_mean;
    double log_sd;
    double gcv;
} GeomResult;

enum GeomStatus {
    ACC_OK = 0,
    ACC_INVALID = 1,
    ACC_IO = 2,
    ACC_RANGE = 3
};

int acc_flat(const double *flat, size_t n, size_t shard_rows, GeomResult *out);
int acc_file(const char *path, size_t shard_rows, GeomResult *out);

#endif
