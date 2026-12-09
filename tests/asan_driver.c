#include "../src/wass.h"
#include <assert.h>
#include <math.h>

int main(void)
{
    WassResult result;
    const double small[] = {-1, 1, 0, 3, 1, 1, 7, 0, 0};
    const double weighted[] = {5, 2, 0, 5, 6, 1, 7, 0, 1};
    const double bad[] = {0, 2, 0, 0, -1, 1};

    assert(wass_flat(small, 3, 1, &result) == 0);
    assert(result.n == 3 && result.positive[0] == 1 && result.positive[1] == 1);
    assert(result.w1 == 4 && result.w2 == 4 && result.ks == 1);
    assert(wass_flat(weighted, 3, 4096, &result) == 0);
    assert(result.w1 == 0 && result.w2 == 0 && result.ks == 0 && isnan(result.shift_ratio));
    assert(wass_flat(bad, 2, 1, &result) != 0);
    return 0;
}
