#ifndef TSCORE_H
#define TSCORE_H

#include <stdint.h>

enum {
    TS_OK, TS_IO, TS_FORMAT, TS_ARGUMENT, TS_LAG_CAP, TS_SHARDS, TS_RANGE, TS_MEMORY
};

enum { TS_MAX_LAG = 256 };

typedef struct {
    int64_t rows, shards;
    double acf[TS_MAX_LAG + 1];
    double autocov[TS_MAX_LAG + 1];
} TSAcf;

typedef struct {
    int64_t rows, shards;
    double mean, variance, stddev;
} TSEwma;

typedef struct {
    int64_t rows, period;
    double season_r2;
} TSSeason;

int ts_generate(const char *path, int64_t rows, int64_t period, uint64_t seed,
                double offset, double scale, double weight_scale, double trend);
int ts_acf(const char *path, int lag, int64_t shards, TSAcf *out);
int ts_ewma(const char *path, double alpha, int64_t shards, TSEwma *out);
int ts_season(const char *path, int64_t period, TSSeason *out);

#endif
