#include "../src/ktau.h"
#include <assert.h>
#include <math.h>

int main(void)
{
    double rows[] = {
        3.0, 5.0, 2.0,
        1.0, 2.0, 1.0,
        2.0, 1.0, 2.0,
        2.0, 3.0, 2.0,
        1e200, -1e200, 0.0
    };
    KtauResult rep;
    assert(ktau_flat(rows, 5, 2, &rep) == KTAU_OK);
    assert(rep.n == 5 && rep.positive == 4);
    assert(rep.unique_pairs >= 1 && (rep.flags & KTAU_TAU_B) && (rep.flags & KTAU_SOMERS_D));
    assert(isfinite(rep.tau_b) && isfinite(rep.somers_d));
    assert(isfinite(rep.concordant_share) && isfinite(rep.discordant_share));
    assert(ktau_flat(NULL, 1, 1, &rep) == KTAU_INVALID);
    return 0;
}
