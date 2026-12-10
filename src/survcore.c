#include "survcore.h"

#include <float.h>
#include <math.h>

int surv_limits(size_t groups, size_t queries) {
    return groups <= 4 && queries <= 16 ? SURV_OK : SURV_QUERY_CAP;
}

double surv_tick(double time) {
    if (fabs(time) > FLT_MAX) {
        return time;
    }
    return round((double)(float)time * 1000.0) / 1000.0;
}

double surv_advance(Curve *curve, double time, double risk, double observed) {
    if (time > curve->time) {
        curve->area += (time - curve->time) * curve->survival;
        curve->time = time;
    }
    if (observed > 0 && risk > 0) {
        curve->survival *= 1.0 - observed / risk;
        if (risk != observed) {
            curve->greenwood += observed / (risk * (risk - observed));
        }
    }
    return sqrt(curve->survival * curve->survival * curve->greenwood);
}

double surv_joint(double adjustment, double probability, double other, int same) {
    return adjustment * probability * (same - other);
}
