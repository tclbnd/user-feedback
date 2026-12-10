#ifndef RANKCORR_H
#define RANKCORR_H

#include <stddef.h>
#include <stdint.h>

typedef struct {
    uint64_t n;
    uint64_t positive;
    uint64_t unique_pairs;
    double effective_weight;
    double rho;
    double somers_d;
    double tie_correction_x;
    double tie_correction_y;
    int has_rho;
    int has_somers_d;
} RankCorrResult;

enum RankCorrStatus {
    RANKCORR_OK = 0,
    RANKCORR_INVALID = 1,
    RANKCORR_IO = 2,
    RANKCORR_RANGE = 3
};

int rankcorr_flat(const double *flat, size_t n, size_t shard_rows, RankCorrResult *out);
int rankcorr_file(const char *path, size_t shard_rows, RankCorrResult *out);

#endif
