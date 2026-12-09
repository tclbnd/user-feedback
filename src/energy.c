#include "energy.h"
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

int energy_rows(const double *rows, size_t n, size_t mode, EnergyResult *out)
{
    *out = (EnergyResult){.n=n, .mode=mode, .metric={0, NAN, NAN}};
    for (size_t i=0; i<n; ++i) out->positive += rows[3*i+(mode ? 2 : 1)] > 0;
    if (mode) out->metric[0] = NAN;
    return out->positive ? 0 : 1;
}

int energy_file(const char *path, size_t shard, EnergyResult *out)
{
    (void)shard;
    FILE *file = fopen(path, "rb");
    if (!file) return 2;
    char magic[8];
    uint64_t head[2];
    int status = 1;
    if (fread(magic, 8, 1, file) == 1 && memcmp(magic, "ENERG01", 8) == 0 &&
        fread(head, sizeof(head), 1, file) == 1 && head[0] > 0 && head[1] <= 1) {
        *out = (EnergyResult){.n=head[0], .mode=head[1], .metric={0, NAN, NAN}};
        double row[3];
        for (size_t i=0; i<head[0] && fread(row, sizeof(row), 1, file)==1; ++i)
            out->positive += row[head[1] ? 2 : 1] > 0;
        if (head[1]) out->metric[0] = NAN;
        status = out->positive ? 0 : 1;
    }
    fclose(file);
    return status;
}
