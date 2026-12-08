#include <stdio.h>
#include <stddef.h>

int qkernel_summarize(const double *xs, const double *ws, size_t n,
                      const double *qs, size_t nq, double alpha, double huber_k,
                      double *out_q, double *out_median, double *out_mad,
                      double *out_trimmed, double *out_huber, size_t *out_neff);

int main(void) {
    double xs[5] = {1.0, 2.0, 3.0, 4.0, 5.0};
    double ws[5] = {1.0, 1.0, 1.0, 1.0, 1.0};
    double qs[3] = {0.0, 0.5, 1.0};
    double oq[3] = {0};
    double med = 0, mad = 0, tr = 0, hub = 0;
    size_t neff = 0;
    (void)qkernel_summarize(xs, ws, 5, qs, 3, 0.2, 1.345, oq, &med, &mad, &tr, &hub, &neff);
    printf("asan ok\n");
    return 0;
}
