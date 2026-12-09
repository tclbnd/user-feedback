#include "wass.h"
#include <math.h>

int wass_flat(const double *flat, size_t n, size_t shard_rows, WassResult *result)
{
    double total[2] = {0, 0}, sum[2] = {0, 0}, squares[2] = {0, 0};
    *result = (WassResult){.n = n};
    if (!shard_rows)
        return 1;
    for (size_t i = 0; i < n; i++) {
        double x = flat[3*i], weight = flat[3*i+1], group = flat[3*i+2];
        if (!isfinite(x) || !isfinite(weight) || weight < 0 || (group != 0 && group != 1))
            return 1;
        if (!weight)
            continue;
        unsigned sample = (unsigned)group;
        total[sample] += weight;
        sum[sample] += weight * x;
        squares[sample] += weight * x * x;
        result->positive[sample]++;
    }
    if (total[0] <= 0 || total[1] <= 0)
        return 1;
    double a = sum[0]/total[0], b = sum[1]/total[1];
    double va = fmax(0, squares[0]/total[0] - a*a);
    double vb = fmax(0, squares[1]/total[1] - b*b);
    result->w1 = fabs(a-b);
    result->w2 = sqrt((a-b)*(a-b) + fabs(va-vb));
    result->ks = a == b ? 0 : 1;
    result->shift_ratio = result->w2 ? result->w1/result->w2 : NAN;
    return 0;
}
