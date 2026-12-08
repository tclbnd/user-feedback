/* statcore — weighted streaming statistics core (C11). */
#ifndef STATCORE_H
#define STATCORE_H

#include <stddef.h>

#define SC_MAGIC "SCSTREAM"
#define SC_HEADER_BYTES 16

typedef struct {
    long long n;
    double w;
    double w2;
    double sum_wx;
    double sum_wxx;
} sc_acc;

void sc_acc_init(sc_acc *a);
int sc_acc_push(sc_acc *a, double x, double w);
int sc_acc_stream(sc_acc *a, const double *xw, size_t rows);
int sc_acc_merge(const sc_acc *a, const sc_acc *b, sc_acc *out);
double sc_acc_mean(const sc_acc *a);
double sc_acc_variance(const sc_acc *a);
double sc_acc_neff(const sc_acc *a);

int sc_log_softmax(const double *z, size_t k, double *out);

double sc_robust_scale(double *x, size_t n);

int sc_gen_stream(const char *path, long long rows, unsigned long long seed,
                  double offset, double scale, double weight_scale);

#endif
