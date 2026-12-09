#include "../src/deming.h"
#include <assert.h>

int main(void) {
    DemingResult r;
    const double line[] = {0, 1, 1, 2, 5, 1};
    assert(deming_flat(line, 2, 1.0, 1, &r) == DEMING_OK);
    assert(r.n == 2 && r.positive == 2 && r.slope == 2.0 && r.intercept == 1.0);
    return 0;
}
