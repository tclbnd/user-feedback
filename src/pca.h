#ifndef PCA_H
#define PCA_H

#include <stddef.h>
#include <stdint.h>

#define PCA_MAX_FEATURES 16

typedef struct {
    uint64_t n;
    uint64_t features;
    uint64_t k;
    uint64_t positive;
    double total_variance;
    double eigenvalues[PCA_MAX_FEATURES];
    double explained_ratio[PCA_MAX_FEATURES];
    double cumulative_k;
    double reconstruction_mse;
    double effective_rank;
    double spectral_entropy;
    int has_condition;
    double condition_number;
} pca_result_t;

int pca_audit_buffer(const double *rows, size_t n, size_t p, size_t k, pca_result_t *out);
int pca_audit_file(const char *path, size_t k, pca_result_t *out);
/* Streaming file audit; chunk_rows is a hint (0 selects the default). */
int pca_audit_file_ex(const char *path, size_t k, size_t chunk_rows, pca_result_t *out);

#endif
