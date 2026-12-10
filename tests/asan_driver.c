#include "../src/rankcorr.h"
#include <assert.h>
#include <math.h>

int main(void)
{
    double rows[] = {
        1.0, 2.0, 1.0,
        2.0, 4.0, 1.5,
        3.0, 5.0, 2.0,
        4.0, 9.0, 1.0,
        1e200, -1e200, 0.0
    };
    RankCorrResult rep;
    assert(rankcorr_flat(rows, 5, 2, &rep) == RANKCORR_OK);
    assert(rep.n == 5 && rep.positive == 4);
    assert(rep.unique_pairs >= 1);
    assert(isfinite(rep.effective_weight) && rep.effective_weight > 0.0);
    assert(rep.has_rho == 1 && rep.has_somers_d == 1);
    assert(isfinite(rep.rho) && isfinite(rep.somers_d));
    assert(isfinite(rep.tie_correction_x) && isfinite(rep.tie_correction_y));
    assert(rankcorr_flat(NULL, 1, 1, &rep) == RANKCORR_INVALID);
    return 0;
}
