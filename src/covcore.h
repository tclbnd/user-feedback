#ifndef COVCORE_H
#define COVCORE_H

#include <stdint.h>

typedef struct CvAcc CvAcc;

CvAcc *cv_acc_create(int cols);
void cv_acc_destroy(CvAcc *acc);
void cv_acc_push(CvAcc *acc, double w, const double *row);
int cv_acc_finalize(const CvAcc *acc, double *out_wsum, double *out_neff,
                    double *out_mean, double *out_cov);

int cv_symmetric_eigs(int cols, const double *cov, double *out_min, double *out_max);
int cv_mahalanobis_sq(int cols, const double *mean, const double *cov,
                      int nq, const double *queries, double *out_d2);

#endif
