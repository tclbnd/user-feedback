#ifndef LREG_H
#define LREG_H
#include <stddef.h>

#define LREG_MAX 16
#define LREG_MAGIC "LRGST01"
enum { LREG_OK, LREG_INPUT, LREG_IO, LREG_RANGE };
typedef struct {
    double intercept, coefficients[LREG_MAX];
    double df, mse, press, gcv;
    size_t positive;
} LregResult;

typedef int (*LregVisit)(void *, size_t, size_t, const double *);
typedef int (*LregScan)(void *, size_t, LregVisit, void *);

int lreg_audit(const double *, size_t, size_t, double, size_t, int,
               LregResult *, double *, double *);
int lreg_file(const char *, double, size_t, int, LregResult *, size_t *, size_t *,
              size_t, double *, double *);
int lreg_generate(const char *, size_t, size_t, unsigned, double);
int lreg_scan_audit(LregScan, void *, size_t, size_t, double, size_t, int,
                    LregResult *, double *, double *);
#endif
