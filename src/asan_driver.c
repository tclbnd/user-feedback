#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stddef.h>

int qkernel_summarize(const double *xs, const double *ws, size_t n,
                      const double *qs, size_t nq, double alpha, double huber_k,
                      double *out_q, double *out_median, double *out_mad,
                      double *out_trimmed, double *out_huber, size_t *out_neff);

/* Exercise several shapes so ASan/UBSan cover degenerate and edge paths. */
static void case_uniform(void) {
    double xs[5] = {1.0, 2.0, 3.0, 4.0, 5.0};
    double ws[5] = {1.0, 1.0, 1.0, 1.0, 1.0};
    double qs[3] = {0.0, 0.5, 1.0};
    double oq[3] = {0};
    double med = 0, mad = 0, tr = 0, hub = 0;
    size_t neff = 0;
    int rc = qkernel_summarize(xs, ws, 5, qs, 3, 0.2, 1.345,
                               oq, &med, &mad, &tr, &hub, &neff);
    assert(rc == 0);
    assert(fabs(med - 3.0) < 1e-12);
    assert(fabs(oq[0] - 1.0) < 1e-12);
    assert(fabs(oq[2] - 5.0) < 1e-12);
    assert(fabs(mad - 1.4826) < 1e-9);
    assert(neff == 5);
}

static void case_degenerate_and_zeroweight(void) {
    /* >half identical -> mad == 0 -> huber falls back to median;
       zero-weight extreme points must be ignored. */
    double xs[6] = {7.0, 7.0, 7.0, 7.0, 1.0, 1e300};
    double ws[6] = {1.0, 1.0, 1.0, 1.0, 0.25, 0.0};
    double qs[1] = {0.5};
    double oq[1] = {0};
    double med = 0, mad = 0, tr = 0, hub = 0;
    size_t neff = 0;
    int rc = qkernel_summarize(xs, ws, 6, qs, 1, 0.1, 1.345,
                               oq, &med, &mad, &tr, &hub, &neff);
    assert(rc == 0);
    assert(med == 7.0);
    assert(mad == 0.0);
    assert(hub == 7.0);
    assert(neff == 5);
}

static void case_invalid_inputs(void) {
    double xs[3] = {1.0, 2.0, 3.0};
    double good_w[3] = {1.0, 1.0, 1.0};
    double bad_w[3] = {1.0, -1.0, 1.0};
    double zero_w[3] = {0.0, 0.0, 0.0};
    double nan_x[3] = {1.0, NAN, 3.0};
    double qs[1] = {0.5};
    double oq[1], med, mad, tr, hub;
    size_t neff;
    assert(qkernel_summarize(xs, bad_w, 3, qs, 1, 0.1, 1.345,
                             oq, &med, &mad, &tr, &hub, &neff) != 0);
    assert(qkernel_summarize(xs, zero_w, 3, qs, 1, 0.1, 1.345,
                             oq, &med, &mad, &tr, &hub, &neff) != 0);
    assert(qkernel_summarize(nan_x, good_w, 3, qs, 1, 0.1, 1.345,
                             oq, &med, &mad, &tr, &hub, &neff) != 0);
    assert(qkernel_summarize(xs, good_w, 3, qs, 1, 0.5, 1.345,
                             oq, &med, &mad, &tr, &hub, &neff) != 0);
}

int main(void) {
    case_uniform();
    case_degenerate_and_zeroweight();
    case_invalid_inputs();
    printf("asan ok\n");
    return 0;
}
