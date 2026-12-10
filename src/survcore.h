#ifndef SURVCORE_H
#define SURVCORE_H

#include <stddef.h>

typedef struct {
    double survival;
    double greenwood;
    double area;
    double time;
} Curve;

enum { SURV_OK, SURV_DATA, SURV_SPEC, SURV_RESOURCE };

/* Legacy low-level helpers.  The report caps are intentionally gone. */
int surv_limits(size_t groups, size_t queries);
double surv_tick(double time);
double surv_advance(Curve *curve, double time, double risk, double observed);
double surv_joint(double adjustment, double probability, double other, int same);

/*
 * Complete weighted Kaplan-Meier / log-rank analysis.
 *
 * The returned JSON is a compact payload:
 *   {"rows":N,"groups":[{"group":id,"survival":[...],"log_survival":[...],
 *    "stderr":[...],"rmst":x}],"logrank":{"chi2":x,"df":d}}
 *
 * On success *out_json is malloc'd and must be released with surv_free_json.
 * On failure the return value is SURV_DATA, SURV_SPEC or SURV_RESOURCE.
 */
int surv_analyze_file(const char *path,
                      const double *times, size_t query_count,
                      double origin, double tau, size_t shards,
                      char **out_json, size_t *out_length);

int surv_analyze_buffer(const unsigned char *data, size_t data_size,
                        const double *times, size_t query_count,
                        double origin, double tau, size_t shards,
                        char **out_json, size_t *out_length);

void surv_free_json(char *json);

#endif
