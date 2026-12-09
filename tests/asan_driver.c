#include "../src/exp.h"
#include <assert.h>
#include <math.h>

int main(void)
{
    double rows[] = {
        1.0, 3.0, 1.0,
        2.0, 5.0, 2.0,
        3.0, 7.0, 1.0,
        4.0, 11.0, 1.5,
        1e200, -1e200, 0.0
    };
    ExpResult rep;
    assert(exp_flat(rows, 5, 0.9, 2, &rep) == EXP_OK);
    assert(rep.n == 5 && rep.positive == 4);
    assert((rep.flags & EXP_PSEUDO_R2) != 0);
    assert(isfinite(rep.slope) && isfinite(rep.intercept));
    assert(isfinite(rep.expectile_loss) && rep.expectile_loss >= 0.0);
    assert(rep.upper_weight_share >= 0.0 && rep.upper_weight_share <= 1.0);
    assert(exp_flat(NULL, 1, 0.9, 1, &rep) == EXP_INVALID);
    return 0;
}
