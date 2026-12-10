#ifndef KTAU_H
#define KTAU_H

#include <stddef.h>
#include <stdint.h>

enum KtauFlag {
    KTAU_TAU_B = 1u,    /* tau_b defined (both x and y have >= 2 distinct values) */
    KTAU_SOMERS_D = 2u  /* somers_d defined (x has >= 2 distinct values) */
};

typedef struct {
    uint64_t n;
    uint64_t positive;
    uint64_t unique_pairs;
    uint32_t flags;
    double tau_b;
    double somers_d;
    double concordant_share;
    double discordant_share;
} KtauResult;

enum KtauStatus {
    KTAU_OK = 0,
    KTAU_INVALID = 1,
    KTAU_IO = 2,
    KTAU_RANGE = 3
};

int ktau_flat(const double *flat, size_t n, size_t shard_rows, KtauResult *out);
int ktau_file(const char *path, size_t shard_rows, KtauResult *out);

#endif
