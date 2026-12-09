#include "../src/beta.h"

#include <assert.h>
#include <math.h>

int main(void)
{
    double rows[] = {0, 1, 1, 1, 4, 2, 3, 5, 1, 8, -2, 0};
    BetaResult result;
    assert(beta_flat(rows, 4, 2, &result) == BETA_OK);
    assert(result.n == 4 && result.positive == 3);
    assert((result.flags & BETA_DEFINED) && isfinite(result.beta));
    assert(result.tracking_error > 0);
    assert(beta_flat(NULL, 1, 1, &result) == BETA_INVALID);

    assert(beta_file("examples/sample.bin", 2, &result) == BETA_OK);
    assert(result.n == 3 && result.positive == 3);
    assert(fabs(result.alpha - 1.0) < 1e-12);
    return 0;
}
