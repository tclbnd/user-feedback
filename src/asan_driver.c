#include <stdio.h>
#include <stdint.h>
#include <stddef.h>

int hkernel_analyze(const int32_t *a, const int32_t *b, const double *w, size_t n, int n_bins,
                    double *out_metrics, size_t *out_npos);

int main(void) {
    int32_t a[4] = {0, 1, 0, 1};
    int32_t b[4] = {0, 1, 0, 1};
    double w[4] = {1.0, 1.0, 1.0, 1.0};
    double m[8] = {0};
    size_t npos = 0;
    (void)hkernel_analyze(a, b, w, 4, 2, m, &npos);
    printf("asan ok\n");
    return 0;
}
