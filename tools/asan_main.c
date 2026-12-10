#include "../src/survcore.h"

#include <assert.h>
#include <float.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>

int main(void) {
    Curve single = {1, 0, 0, 0};
    assert(surv_limits(4, 16) == SURV_OK);
    assert(surv_limits(5, 16) == SURV_QUERY_CAP);
    assert(surv_limits(4, 17) == SURV_QUERY_CAP);
    assert(surv_limits(SIZE_MAX, SIZE_MAX) == SURV_QUERY_CAP);
    assert(surv_tick(DBL_MAX) == DBL_MAX);
    assert(isfinite(surv_advance(&single, 1, 3, 1)));
    assert(isfinite(surv_advance(&single, 2, 2, 0)));
    assert(surv_advance(&single, 3, 1, 1) == 0);
    assert(single.survival == 0);
    assert(surv_joint(2, 0.5, 0.5, 1) == 0.5);
    puts("native diagnostics passed");
    return 0;
}
