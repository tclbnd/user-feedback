#ifndef BETA_H
#define BETA_H

#include <stddef.h>
#include <stdint.h>

enum BetaFlag {
    BETA_DEFINED = 1u,
    BETA_INFO_DEFINED = 2u,
    BETA_DOWNSIDE_DEFINED = 4u
};

enum BetaStatus {
    BETA_OK = 0,
    BETA_INVALID = 1,
    BETA_IO = 2,
    BETA_RANGE = 3
};

typedef struct {
    uint64_t n;
    uint64_t positive;
    uint32_t flags;
    double beta;
    double alpha;
    double tracking_error;
    double info_ratio;
    double downside_beta;
} BetaResult;

int beta_flat(const double *flat, size_t n, size_t shard_rows, BetaResult *out);
int beta_file(const char *path, size_t shard_rows, BetaResult *out);

#endif
