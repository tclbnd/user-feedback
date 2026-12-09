#include "evt.h"
#include <math.h>
#include <stdlib.h>

static int descending(const void *first, const void *second) {
    const double a = *(const double *)first, b = *(const double *)second;
    return (a < b) - (a > b);
}

int evt_audit_buffer(const double *rows, size_t n, double f, double period, size_t shard, evt_result *out) {
    if (!rows || !out || !n || n > SIZE_MAX / (2 * sizeof(double)) ||
        !(f > 0 && f < 1) || !(period > 1) || !shard) return 1;
    double *ordered = malloc(n * 2 * sizeof(double));
    if (!ordered) return 1;
    size_t positive = 0;
    for (size_t i = 0; i < n; ++i) {
        double x = rows[2*i], w = rows[2*i+1];
        if (!isfinite(x) || x <= 0 || !isfinite(w) || w < 0) {
            free(ordered);
            return 1;
        }
        if (!w) continue;
        ordered[2*positive] = x;
        ordered[2*positive++ + 1] = w;
    }
    if (!positive) { free(ordered); return 1; }
    qsort(ordered, positive, 2 * sizeof(double), descending);
    size_t tail = (size_t)ceil(f * positive);
    double threshold = ordered[2*(tail-1)], total = 0, excess = 0, logsum = 0, squares = 0;
    for (size_t i = 0; i < tail; ++i) {
        double x = ordered[2*i], w = ordered[2*i+1], ratio = log(x) - log(threshold);
        total += w;
        excess += w * (x - threshold);
        logsum += w * ratio;
        squares += w * ratio * ratio;
    }
    double mean = excess / total, hill = logsum / total;
    double moment = squares > 0 ? hill + 1 - 0.5 / (1 - hill * hill / (squares / total)) : NAN;
    double level = threshold + mean * log(period);
    *out = (evt_result){n, positive, threshold, mean, mean / threshold, hill, moment, NAN, level};
    free(ordered);
    return 0;
}
