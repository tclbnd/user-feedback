#include "calcore.h"

#include <math.h>

int cal_bins(size_t bins)
{
    return bins > 0 && bins <= 32 ? CAL_OK : CAL_BIN_CAP;
}

void cal_point(double logit, int32_t label, double eps, struct CalPoint *out)
{
    if (!out) {
        return;
    }
    double probability = 1.0 / (1.0 + exp(-logit));
    double residual = probability - label;
    double observed = label ? probability : 1.0 - probability;
    out->probability = probability;
    out->squared_error = residual * residual;
    out->loss = -log(fmax(eps, observed));
}
