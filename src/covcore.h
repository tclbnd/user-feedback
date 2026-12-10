#ifndef COVCORE_H
#define COVCORE_H

#include <stdint.h>

typedef struct CvAcc CvAcc;

CvAcc *cv_acc_create(int cols);
void cv_acc_destroy(CvAcc *acc);
void cv_acc_push(CvAcc *acc, double w, const double *row);
int cv_acc_merge(CvAcc *dst, const CvAcc *src);
int cv_acc_finalize(const CvAcc *acc, double *out_wsum, double *out_neff,
                    double *out_mean, double *out_cov);

int cv_symmetric_eigs(int cols, const double *cov, double *out_min, double *out_max);
int cv_mahalanobis_sq(int cols, const double *mean, const double *cov,
                      int nq, const double *queries, double *out_d2);

/* Streaming whole-file entry points (CVMAT001 format). */
int cv_file_cov(const char *path, int shards, double *out_wsum, double *out_neff,
                double *out_mean, double *out_cov);
int cv_file_spearman(const char *path, int col_a, int col_b, double *out_rho,
                     int64_t *out_ties_a, int64_t *out_ties_b);

#endif
