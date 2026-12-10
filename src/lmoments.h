#ifndef LMOMENTS_H
#define LMOMENTS_H

#include <stddef.h>
#include <stdint.h>

enum LmomentFlag {
    LMOM_SCALE = 1u /* l_skew and l_kurt are defined (l2 > 0) */
};

typedef struct {
    uint64_t n;
    uint64_t positive;
    uint32_t flags;
    double l1;
    double l2;
    double l_skew;
    double l_kurt;
} LmomentResult;

enum LmomentStatus {
    LMOM_OK = 0,
    LMOM_INVALID = 1,
    LMOM_IO = 2,
    LMOM_RANGE = 3
};

int lmom_flat(const double *flat, size_t n, size_t shard_rows, LmomentResult *out);
int lmom_file(const char *path, size_t shard_rows, LmomentResult *out);

#endif
