#ifndef RANK_H
#define RANK_H
#include <stddef.h>
#include <stdint.h>
enum rank_status { RANK_OK, RANK_INVALID, RANK_IO, RANK_MEMORY, RANK_RANGE };
typedef struct {
    uint64_t n, positive;
    double rank_mean_x, rank_mean_y;
    double rank_variance_x, rank_variance_y;
    double median_delta, rho_s, rank_variance_ratio;
    int has_rho, has_ratio;
} RankResult;
int rank_audit_buffer(const double *rows, size_t n, size_t shard_rows, RankResult *out);
int rank_audit_file(const char *path, size_t shard_rows, RankResult *out);
#endif
