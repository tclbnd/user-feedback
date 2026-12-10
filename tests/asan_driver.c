#include "locreg.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>

int main(void) {
    const double rows[] = {0, 4, 1, 1, 4, 3, 2, 4, 1, 100, 91, 0};
    const double bad[] = {0, 4, -1};
    locreg_result result;
    assert(locreg_audit(rows, 4, 0.5, 5, 1, &result) == 0);
    assert(result.n == 4 && result.positive == 3);
    assert(fabs(result.grid[2][1] - 4) < 1e-12);
    assert(locreg_audit(bad, 1, 0.5, 5, 1, &result) != 0);
    puts("native diagnostics passed");
}
