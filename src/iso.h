#ifndef ISO_H
#define ISO_H

#include <stddef.h>
#include <stdint.h>

enum IsoFlag {
    ISO_R2 = 1u /* r2 defined (total y variance > 0) */
};

typedef struct {
    uint64_t n;
    uint64_t positive;
    uint64_t blocks;
    uint32_t flags;
    double rmse;
    double r2;
    double fit_min;
    double fit_max;
} IsoResult;

enum IsoStatus {
    ISO_OK = 0,
    ISO_INVALID = 1,
    ISO_IO = 2,
    ISO_RANGE = 3
};

int iso_flat(const double *flat, size_t n, size_t shard_rows, IsoResult *out);
int iso_file(const char *path, size_t shard_rows, IsoResult *out);

#endif
