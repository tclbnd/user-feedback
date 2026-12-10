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

/*
 * Weighted asymmetric tau-expectile linear regression.
 *
 * flat:   n packed (x, y, weight) triples. Every value must be finite,
 *         weights must be non-negative. Rows with weight == 0 are
 *         validated but excluded from the fit. At least two positive
 *         weight rows with non-identical x are required.
 * tau:    finite, strictly inside (0, 1).
 * shard_rows: positive chunk size (only meaningful for file IO). Values
 *         larger than SIZE_MAX must be clamped by the caller.
 *
 * Returns EXP_OK on success, EXP_INVALID for malformed/degenerate input,
 * EXP_IO for IO failures and EXP_RANGE when a final statistic cannot be
 * represented as a finite double.
 */
int exp_flat(const double *flat, size_t n, double tau, size_t shard_rows, ExpResult *out);
int exp_file(const char *path, double tau, size_t shard_rows, ExpResult *out);

#endif
