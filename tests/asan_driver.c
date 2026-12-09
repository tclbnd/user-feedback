#include "mstat.h"
#include <assert.h>
#include <math.h>

int main(void) {
    const double small[] = {-2, 1, 0, 1, 2, 1, 400, 0};
    const double constant[] = {17, 2, 17, 1};
    const double invalid[] = {0, -1};
    double result[8];
    assert(summary(small, 4, 1.345, result) == 3);
    assert(result[0] == 0 && result[1] == 2);
    assert(summary(constant, 2, 1.345, result) == 2);
    assert(result[2] == 17 && result[3] == 0 && isnan(result[5]));
    assert(summary(invalid, 1, 1.345, result) == 0);
    return 0;
}
