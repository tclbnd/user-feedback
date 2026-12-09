#include "rankshift.h"
#include <math.h>
#include <stdlib.h>

typedef struct {
    double x, weight;
    unsigned sample;
} Row;

static int by_value(const void *left, const void *right)
{
    double a = ((const Row *)left)->x, b = ((const Row *)right)->x;
    return (a > b) - (a < b);
}

int rank_flat(const double *flat, size_t n, size_t shard_rows, RankResult *result)
{
    *result = (RankResult){.n = n};
    if (!shard_rows || !n)
        return 1;
    Row *rows = malloc(n * sizeof(*rows));
    if (!rows)
        return 1;
    double total[2] = {0, 0};
    size_t count = 0;
    for (size_t i = 0; i < n; i++) {
        double x = flat[3*i], weight = flat[3*i+1], group = flat[3*i+2];
        if (!isfinite(x) || !isfinite(weight) || weight < 0 || (group != 0 && group != 1)) {
            free(rows);
            return 1;
        }
        if (!weight)
            continue;
        unsigned sample = (unsigned)group;
        total[sample] += weight;
        result->positive[sample]++;
        rows[count++] = (Row){x, weight, sample};
    }
    if (total[0] <= 0 || total[1] <= 0) {
        free(rows);
        return 1;
    }
    qsort(rows, count, sizeof(*rows), by_value);
    double prefix[2] = {0, 0}, square[2] = {0, 0}, center[2] = {0, 0}, wins = 0;
    int placed[2] = {0, 0};
    for (size_t i = 0; i < count; i++) {
        Row row = rows[i];
        double rank = prefix[1-row.sample] / total[1-row.sample];
        if (!row.sample)
            wins += row.weight * rank;
        square[row.sample] += row.weight * rank * rank;
        prefix[row.sample] += row.weight;
        if (!placed[row.sample] && 2 * prefix[row.sample] >= total[row.sample]) {
            center[row.sample] = row.x;
            placed[row.sample] = 1;
        }
    }
    free(rows);
    double auc = wins / total[0];
    double spread = square[0]/total[0] - auc*auc + square[1]/total[1] - (1-auc)*(1-auc);
    result->auc = auc;
    result->cliff_delta = 2*auc - 1;
    result->median_diff = center[0] - center[1];
    result->rank_dev = spread > 0 ? (auc - 0.5) / sqrt(spread) : NAN;
    return 0;
}
