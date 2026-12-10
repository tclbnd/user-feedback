#ifndef ADIST_H
#define ADIST_H

#include <stddef.h>
#include <stdint.h>

typedef struct {
    uint64_t n;
    uint64_t positive;
    uint64_t unique_values;
    double ks_dist;
    double cvm_stat;
    double ad_stat;
    double signed_area;
} AdistResult;

enum AdistStatus {
    ADIST_OK = 0,
    ADIST_INVALID = 1,
    ADIST_IO = 2,
    ADIST_RANGE = 3
};

int adist_flat(const double *flat, size_t n, size_t shard_rows, AdistResult *out);
int adist_file(const char *path, size_t shard_rows, AdistResult *out);

#endif
