#include "../src/calcore.h"

#include <assert.h>
#include <float.h>
#include <math.h>
#include <stdio.h>

int main(void)
{
    assert(cal_bins(1) == CAL_OK);
    assert(cal_bins(32) == CAL_OK);
    assert(cal_bins(33) == CAL_BIN_CAP);
    assert(cal_bins(SIZE_MAX) == CAL_BIN_CAP);
    assert(cal_bins(0) == CAL_BIN_CAP);
    struct CalPoint point;
    const double scores[] = {-DBL_MAX, -500, -1, 0, 1, 500, DBL_MAX};
    for (size_t i = 0; i < sizeof(scores) / sizeof(scores[0]); i++) {
        for (int32_t label = 0; label <= 1; label++) {
            cal_point(scores[i], label, 0.001, &point);
            assert(point.probability >= 0 && point.probability <= 1);
            assert(point.squared_error >= 0 && point.squared_error <= 1);
            assert(isfinite(point.loss));
            cal_point(scores[i], label, 0, &point);
            assert(!isnan(point.loss));
        }
    }
    cal_point(1.0, 1, 0, NULL);
    puts("ASan/UBSan OK");
    return 0;
}
