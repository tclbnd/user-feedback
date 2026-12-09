#ifndef RANKSHIFT_H
#define RANKSHIFT_H
#include <stddef.h>
#include <stdint.h>

typedef struct {
    uint64_t n, positive[2];
    double auc, cliff_delta, median_diff, rank_dev;
} RankResult;

int rank_flat(const double *flat, size_t n, size_t shard_rows, RankResult *result);
#endif
