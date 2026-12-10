#include "../src/distcmp.h"
#include <assert.h>
#include <math.h>

int main(void)
{
    double rows[] = {
        1.0, 1.0, 0.0,
        2.0, 1.0, 0.0,
        3.0, 1.0, 1.0,
        4.0, 1.0, 1.0,
        1e200, 0.0, 0.0
    };
    DistCmpResult rep;
    assert(distcmp_flat(rows, 5, 2, &rep) == DISTCMP_OK);
    assert(rep.n == 5 && rep.positive == 4);
    assert(rep.unique_points >= 1);
    assert(isfinite(rep.weight_0) && rep.weight_0 > 0.0);
    assert(isfinite(rep.weight_1) && rep.weight_1 > 0.0);
    assert(isfinite(rep.ks_stat) && isfinite(rep.ks_at) && isfinite(rep.ks_signed));
    assert(isfinite(rep.w1_distance) && isfinite(rep.w1_normalized));
    assert(distcmp_flat(NULL, 1, 1, &rep) == DISTCMP_INVALID);
    return 0;
}
