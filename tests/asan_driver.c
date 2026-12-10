#include "../src/adist.h"
#include <assert.h>
#include <math.h>

int main(void)
{
    double rows[] = {
        0.0, 1.0, 1.0,
        0.0, 2.0, 1.0,
        1.0, 3.0, 1.0,
        1.0, 4.0, 1.0,
        0.0, 1e200, 0.0
    };
    AdistResult rep;
    assert(adist_flat(rows, 5, 2, &rep) == ADIST_OK);
    assert(rep.n == 5 && rep.positive == 4);
    assert(rep.unique_values >= 1);
    assert(isfinite(rep.ks_dist) && isfinite(rep.cvm_stat));
    assert(isfinite(rep.ad_stat) && isfinite(rep.signed_area));
    assert(adist_flat(NULL, 1, 1, &rep) == ADIST_INVALID);
    return 0;
}
