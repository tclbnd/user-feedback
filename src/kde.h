#ifndef KDE_H
#define KDE_H

#include <stddef.h>
#include <stdint.h>

#define KDE_MIN_GRID 8
#define KDE_MAX_GRID 256

typedef struct {
    uint64_t n;
    uint64_t positive;
    double n_eff;
    double mean;
    double std;
    double iqr;
    double bandwidth;
    double grid_mass;
    double roughness;
    int has_entropies;
    double differential_entropy;
    double renyi2_entropy;
    double mode_z;
    double peak_scaled_density;
} kde_result_t;

int kde_audit_buffer(const double *rows, size_t n, size_t grid_size, double bw_scale, kde_result_t *out);
int kde_audit_file(const char *path, size_t grid_size, double bw_scale, kde_result_t *out);

#endif
