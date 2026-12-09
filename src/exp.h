#ifndef EXP_H
#define EXP_H

#include <stddef.h>
#include <stdint.h>

enum ExpFlag {
    EXP_PSEUDO_R2 = 1u /* pseudo_r2 defined (null expectile loss > 0) */
};

typedef struct {
    uint64_t n;
    uint64_t positive;
    uint32_t flags;
    double tau;
    double slope;
    double intercept;
    double expectile_loss;
    double pseudo_r2;
    double upper_weight_share;
} ExpResult;

enum ExpStatus {
    EXP_OK = 0,
    EXP_INVALID = 1,
    EXP_IO = 2,
    EXP_RANGE = 3
};

int exp_flat(const double *flat, size_t n, double tau, size_t shard_rows, ExpResult *out);
int exp_file(const char *path, double tau, size_t shard_rows, ExpResult *out);

#endif
