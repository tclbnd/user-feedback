#include "mstat.h"
#include <math.h>
#include <stdlib.h>

static int compare(const void *a, const void *b) {
    double x = *(const double *)a, y = *(const double *)b;
    return (x > y) - (x < y);
}

int summary(const double *rows, size_t count, double k, double *output) {
    double *values = malloc(count * sizeof(*values));
    if (!values || !count || k <= 0) {
        free(values);
        return 0;
    }
    size_t active = 0;
    double weight = 0, center = 0, square = 0;
    for (size_t i = 0; i < count; i++) {
        double x = rows[2 * i], w = rows[2 * i + 1];
        if (!isfinite(x) || !isfinite(w) || w < 0) {
            free(values);
            return 0;
        }
        if (!w) continue;
        values[active++] = x;
        weight += w;
        center += w * x;
        square += w * x * x;
    }
    if (!active) {
        free(values);
        return 0;
    }
    qsort(values, active, sizeof(*values), compare);
    const double median = (values[(active - 1) / 2] + values[active / 2]) * 0.5;
    for (size_t i = 0; i < active; i++) values[i] = fabs(values[i] - median);
    qsort(values, active, sizeof(*values), compare);
    const double mad = (values[(active - 1) / 2] + values[active / 2]) * 0.5;
    center /= weight;
    double spread = sqrt(fmax(0, square / weight - center * center));
    double outliers = 0;
    for (size_t i = 0; i < count; i++) {
        if (fabs(rows[2 * i] - center) > k * spread) outliers += rows[2 * i + 1];
    }
    output[0] = median;
    output[1] = mad;
    output[2] = mad ? center : median;
    output[3] = mad ? spread : 0;
    output[4] = outliers / weight;
    output[5] = mad && spread ? 1.0 : NAN;
    output[6] = median;
    output[7] = mad;
    free(values);
    return (int)active;
}
