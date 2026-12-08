#ifndef SURVCORE_H
#define SURVCORE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    SURV_OK = 0,
    SURV_DATA = 1,
    SURV_RESOURCE = 2,
    SURV_SPEC = 3
};

typedef struct {
    double survival;
    double greenwood;
    double area;
    double time;
} Curve;

typedef struct SurvResult {
    size_t rows;
    size_t group_count;
    int32_t *groups;
    size_t query_count;
    double *survival;
    double *stderr_values;
    double *rmst;
    double chi2;
    int df;
} SurvResult;

int surv_analyze(const char *path,
                 const double *times,
                 size_t query_count,
                 double origin,
                 double tau,
                 size_t shards,
                 SurvResult *result);
void surv_result_free(SurvResult *result);

/* Small compatibility/native-diagnostic helpers. */
int surv_limits(size_t groups, size_t queries);
double surv_tick(double time);
double surv_advance(Curve *curve, double time, double risk, double observed);
double surv_joint(double adjustment, double probability, double other, int same);

#ifdef __cplusplus
}
#endif

#endif
