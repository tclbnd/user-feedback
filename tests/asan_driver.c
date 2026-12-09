#include "../src/rankshift.h"
#include <assert.h>
#include <math.h>

int main(void)
{
    RankResult result;
    const double small[] = {-1, 1, 0, 3, 1, 1, 7, 0, 0};
    const double shared[] = {5, 2, 0, 5, 6, 1, 7, 0, 1};
    const double bad[] = {0, 2, 0, 0, -1, 1};

    assert(rank_flat(small, 3, 1, &result) == 0);
    assert(result.n == 3 && result.positive[0] == 1 && result.positive[1] == 1);
    assert(result.auc == 0 && result.cliff_delta == -1 && result.median_diff == -4);
    assert(isnan(result.rank_dev));
    assert(rank_flat(shared, 3, 4096, &result) == 0);
    assert(result.median_diff == 0 && isnan(result.rank_dev));
    assert(rank_flat(bad, 2, 1, &result) != 0);
    return 0;
}
