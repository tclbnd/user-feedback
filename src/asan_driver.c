#include "core.h"

#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

int main(void) {
    enum { N = 32769, SHARDS = 2049 };
    double *x = malloc(N * sizeof(*x)), *y = malloc(N * sizeof(*y));
    double *w = malloc(N * sizeof(*w));
    uint32_t *g = malloc(N * sizeof(*g));
    Span *spans = calloc(SHARDS, sizeof(*spans));
    assert(x && y && w && g && spans);
    corr_fixture(x, y, w, g, N);

    for (size_t s = 0; s < SHARDS; s++) {
        size_t from = s * N / SHARDS, to = (s + 1) * N / SHARDS;
        spans[s] = (Span){x + from, y + from, w + from, g + from, to - from};
    }
    Report report;
    assert(corr_report(spans, SHARDS, &report) == CORR_OK);
    assert(report.count == N && isfinite(report.partial) && isfinite(report.spearman));
    assert(report.concordance >= 0.0 && report.concordance <= 1.0);
    g[0] = UINT32_MAX;
    w[1] = 1e-275;
    assert(corr_report(spans, SHARDS, &report) == CORR_OK);
    assert(isfinite(report.spearman) && report.concordance >= 0.0 && report.concordance <= 1.0);
    for (size_t i = 0; i < N; i++) {
        x[i] = i % 3 ? -0.0 : 0.0;
        y[i] = (double)(i % 513);
        w[i] = i % 7 ? 1.0 : 0.0;
    }
    assert(corr_report(spans, SHARDS, &report) == CORR_OK);
    assert(report.partial == 0.0 && report.spearman == 0.0 && report.concordance == 0.0);
    w[N - 1] = -1.0;
    assert(corr_report(spans, SHARDS, &report) == CORR_INPUT);
    assert(corr_report(NULL, 0, &report) == CORR_INPUT);

    free(spans);
    free(g);
    free(w);
    free(y);
    free(x);
    puts("native buffer and shard diagnostics passed");
    return 0;
}
