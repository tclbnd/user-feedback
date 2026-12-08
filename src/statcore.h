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
    /* Numerically stable weighted moments.  mean is the weighted mean and
     * m2 is the weighted sum of squared deviations around that mean.
     * origin/shift_mean keep the online Welford state in a small translated
     * coordinate when observations are around 1e9. */
    double mean;
    double m2;
    double origin;
    double shift_mean;
} sc_acc;

typedef struct {
    long long count;
    double weight_sum;
    double weight_sq_sum;
    double mean;
    double variance;
    double neff;
    size_t shards;
} sc_summary;

void sc_acc_init(sc_acc *a);
int sc_acc_push(sc_acc *a, double x, double w);
int sc_acc_stream(sc_acc *a, const double *xw, size_t rows);
int sc_acc_merge(const sc_acc *a, const sc_acc *b, sc_acc *out);
double sc_acc_mean(const sc_acc *a);
double sc_acc_variance(const sc_acc *a);
double sc_acc_neff(const sc_acc *a);

int sc_summarize_stream(const char *path, size_t shards, sc_summary *out);
int sc_robust_scale_files(const char *path_a, const char *path_b,
                          double *out_scale);

int sc_log_softmax(const double *z, size_t k, double *out);

double sc_robust_scale(double *x, size_t n);

int sc_gen_stream(const char *path, long long rows, unsigned long long seed,
                  double offset, double scale, double weight_scale);

#endif
