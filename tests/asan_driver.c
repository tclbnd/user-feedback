#include "../src/lmoments.h"
#include <assert.h>
#include <math.h>

int main(void) {
    LmomentResult r;
    const double pts[] = {0.0, 1.0, 2.0, 1.0, 4.0, 1.0};
    assert(lmom_flat(pts, 3, 2, &r) == LMOM_OK);
    assert(r.n == 3 && r.positive == 3 && r.flags == LMOM_SCALE);
    assert(fabs(r.l1 - 2.0) < 1e-12);
    return 0;
}
