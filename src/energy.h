#ifndef ENERGY_H
#define ENERGY_H
#include <stddef.h>

typedef struct {
    size_t n, positive, mode;
    double metric[3];
} EnergyResult;

int energy_rows(const double *rows, size_t n, size_t mode, EnergyResult *out);
int energy_file(const char *path, size_t shard, EnergyResult *out);
const char *energy_last_error(void);

#endif
