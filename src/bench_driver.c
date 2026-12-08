#include "core.h"

#include <stdio.h>
#include <stdlib.h>
#include <sys/resource.h>
#include <time.h>

static double now_seconds(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

int main(void) {
    const size_t n = 500000;
    double *x = malloc(n * sizeof(*x));
    double *y = malloc(n * sizeof(*y));
    double *w = malloc(n * sizeof(*w));
    uint32_t *g = malloc(n * sizeof(*g));
    if (!x || !y || !w || !g) return 3;
    corr_fixture(x, y, w, g, n);
    Span span = {x, y, w, g, n};

    double start = now_seconds();
    Report report;
    int rc = corr_report(&span, 1, &report);
    double elapsed = now_seconds() - start;
    struct rusage after;
    getrusage(RUSAGE_SELF, &after);
    if (rc != CORR_OK) {
        fprintf(stderr, "corr_report failed: %d\n", rc);
        return 4;
    }
    long peak = after.ru_maxrss; /* bytes on macOS, KiB on Linux */
#ifdef __APPLE__
    double peak_mib = (double)peak / (1024.0 * 1024.0);
#else
    double peak_mib = (double)peak / 1024.0;
#endif
    printf("partial=%.15f spearman=%.15f concordance=%.15f n=%zu\n",
           report.partial, report.spearman, report.concordance, report.count);
    printf("seconds=%.7f peak_mib=%.3f\n", elapsed, peak_mib);
    free(g);
    free(w);
    free(y);
    free(x);
    return 0;
}
