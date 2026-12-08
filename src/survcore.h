#ifndef SURVCORE_H
#define SURVCORE_H
#include <stddef.h>

typedef struct {
    double survival;
    double greenwood;
    double area;
    double time;
} Curve;

enum { SURV_OK, SURV_DATA, SURV_QUERY_CAP };

int surv_limits(size_t groups, size_t queries);
double surv_tick(double time);
double surv_advance(Curve *curve, double time, double risk, double observed);

double surv_joint(double adjustment, double probability, double other, int same);

#endif
