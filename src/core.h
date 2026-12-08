#ifndef CORR_CORE_H
#define CORR_CORE_H

#include <stddef.h>
#include <stdint.h>

typedef struct {
    const double *x, *y, *w;
    const uint32_t *group;
    size_t n;
} Span;

typedef struct {
    double partial, spearman, concordance;
    size_t count;
} Report;

enum { CORR_OK, CORR_INPUT, CORR_MEMORY };

int corr_report(const Span *spans, size_t count, Report *out);
void corr_fixture(double *x, double *y, double *w, uint32_t *group, size_t n);

#endif
