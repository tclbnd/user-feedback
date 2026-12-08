#include <stddef.h>

int qkernel_summarize(const double *xs, const double *ws, size_t n,
                      const double *qs, size_t nq, double alpha, double huber_k,
                      double *out_q, double *out_median, double *out_mad,
                      double *out_trimmed, double *out_huber, size_t *out_neff) {
    (void)xs; (void)ws; (void)n; (void)qs; (void)nq; (void)alpha; (void)huber_k;
    (void)out_q; (void)out_median; (void)out_mad; (void)out_trimmed; (void)out_huber; (void)out_neff;
    return -1;
}
