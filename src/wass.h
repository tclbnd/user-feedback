#ifndef WASS_H
#define WASS_H
#include <stddef.h>
#include <stdint.h>

typedef struct {
    uint64_t n, positive[2];
    double w1, w2, ks, shift_ratio;
} WassResult;

int wass_flat(const double *flat, size_t n, size_t shard_rows, WassResult *result);
#endif
