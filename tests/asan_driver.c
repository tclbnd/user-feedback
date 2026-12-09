#include "mstat.h"
#include <assert.h>
#include <math.h>

int main(void) {
    const double small[] = {-2, 1, 0, 1, 2, 1, 400, 0};
    const double constant[] = {17, 2, 17, 1};
    const double invalid[] = {0, -1};
    const double degenerate[] = {4, 6, 4, 1, -9, 2, 100, 1, 50, 0};
    const double half_split[] = {1, 1, 4, 1};
    const double nonfinite_value[] = {NAN, 1, 2, 1};
    const double nonfinite_weight[] = {1, INFINITY, 2, 1};
    const double all_zero_weight[] = {1, 0, 2, 0};
    double result[8];
    assert(summary(small, 4, 1.345, result) == 3);
    assert(result[0] == 0 && result[1] == 2);
    assert(summary(constant, 2, 1.345, result) == 2);
    assert(result[2] == 17 && result[3] == 0 && isnan(result[5]));
    assert(summary(invalid, 1, 1.345, result) == 0);

    assert(summary(degenerate, 5, 1.345, result) == 4);
    assert(result[0] == 4 && result[1] == 0);
    assert(result[2] == 4 && result[3] == 0);
    assert(result[6] == 4 && result[7] == 0);
    assert(isnan(result[5]));
    assert(fabs(result[4] - 0.3) < 1e-15);

    assert(summary(half_split, 2, 1.345, result) == 2);
    assert(result[0] == 2.5);

    assert(summary(nonfinite_value, 2, 1.345, result) == 0);
    assert(summary(nonfinite_weight, 2, 1.345, result) == 0);
    assert(summary(all_zero_weight, 2, 1.345, result) == 0);
    assert(summary(small, 4, 0.0, result) == 0);
    assert(summary(small, 4, -1.0, result) == 0);
    assert(summary(small, 4, NAN, result) == 0);
    assert(summary(NULL, 0, 1.345, result) == 0);
    return 0;
}
