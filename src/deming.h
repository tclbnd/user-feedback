#ifndef DEMING_H
#define DEMING_H

#include <stddef.h>
#include <stdint.h>

enum DemingFlag {
    DEMING_FIT = 1u,     /* slope, intercept, orth_rmse and var_explained are defined */
    DEMING_LINEAR = 2u   /* pearson_r is defined */
};

typedef struct {
    uint64_t n;
    uint64_t positive;
    uint32_t flags;
    double slope;
    double intercept;
    double orth_rmse;
    double pearson_r;
    double var_explained;
} DemingResult;

enum DemingStatus {
    DEMING_OK,
    DEMING_INVALID,
    DEMING_IO,
    DEMING_RANGE
};

/* Both entry points keep the caller's storage; deming_file uses one bounded
 * shard buffer internally, so peak memory stays independent of row count. */
int deming_flat(const double *flat, size_t n, double ratio, size_t shard_rows, DemingResult *result);
int deming_file(const char *path, double ratio, size_t shard_rows, DemingResult *result);

#endif
